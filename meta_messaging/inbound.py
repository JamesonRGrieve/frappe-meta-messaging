# SPDX-License-Identifier: AGPL-3.0-or-later
"""Stored webhook events → conversations, CRM leads and Communications.

Each Meta Webhook Event is processed in one transaction: every message in it lands, or none does and
the event is retried. A message is keyed by its Meta message id (``Communication.meta_message_id``,
unique), so a retry, Meta's redelivery or the echo of our own send never adds it twice.

- A message from a person: their conversation (made on first contact, with a new CRM Lead unless
  Create Leads is off), a Received Chat Communication on the conversation's lead or deal, the
  conversation marked unread, and a CRM notification to the lead or deal's owner and assignees.
- An echo (the Page's own message): recorded as Sent unless it is already there (sent from the CRM).
  Echoes of messages sent from Meta's own inbox are how those replies reach the timeline.
- A read receipt: every Sent message in the conversation up to the watermark is marked Read (on
  Instagram, up to the message read).
- Instagram DMs (``"object": "instagram"``) reach the Meta Channel whose Instagram Account ID the event
  names, as conversations with platform Instagram: their leads' source is "Instagram", their form
  "Instagram: <Page name>", their campaign source and medium "instagram", and the person's name comes
  from Instagram's ``name`` (else ``@username``).
- WhatsApp (``"object": "whatsapp_business_account"``) reaches the WhatsApp Meta Channel whose Phone Number ID
  (its ``page_id``) the change names. The person's name is the one the payload gives (no profile lookup); a new
  lead gets their number as its mobile number and "WhatsApp" as its source; media is fetched by its id. A status
  update names a message the channel sent: "read" marks it read, "failed" marks it Error and logs Meta's reason,
  "sent" and "delivered" change nothing (Communication has no delivered state).
- A referral (an m.me link, a Click-to-Messenger or Click-to-WhatsApp ad, a Get Started tap from one, or a
  message from an ad): kept on the conversation until its lead is made, then never changed.
- A new lead's source is Settings → Lead Source ("Facebook Messenger" by default, made if missing),
  written only over an empty or generic stamp ("Web Form", "Website"), never over a specific one.
- A new lead carries crm_multi_company's origin fields when that app is installed (checked by field,
  never imported): the channel's business and lead type, the form "Messenger: <Page name>", and from a
  referral the campaign (its ref, else its ad id) with source "facebook" and medium "messenger".
- Deliveries and every other event kind are acknowledged and not stored: Communication has no
  "delivered" state, and the rest (other postbacks, reactions, handovers) aren't handled yet."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

import frappe
from frappe import _
from frappe.utils import add_days, add_to_date, escape_html, get_system_timezone, now_datetime
from meta_messaging import render
from meta_messaging.common import (
	BYTES_PER_MB,
	CHANNEL,
	CHAT_MEDIUM,
	COMMUNICATION,
	CONVERSATION,
	DEAL,
	INSTAGRAM,
	INSTAGRAM_LEAD_SOURCE,
	LEAD,
	LEAD_SOURCE,
	MESSENGER,
	NOTIFICATION_TYPE,
	PREVIEW_CHARS,
	REALTIME_EVENT,
	WEBHOOK_EVENT,
	WHATSAPP,
	WHATSAPP_LEAD_SOURCE,
	channel_token,
	graph,
	settings,
	unknown_name,
)
from meta_messaging.events import (
	Attachment,
	DeliveryEvent,
	Event,
	MessageEvent,
	ReadEvent,
	Referral,
	ReferralEvent,
	StatusEvent,
	parse_payload,
)
from meta_messaging.graph import INSTAGRAM_PROFILE_FIELDS, PROFILE_FIELDS, GraphError
from meta_messaging.install import ensure_lead_source

MAX_ATTEMPTS = 5
SAVEPOINT = "meta_messaging_event"
RETRY_AFTER_MINUTES = 2
DOWNLOADABLE = frozenset({"image", "audio", "video", "file"})
ERROR_CHARS = 1000
# crm_multi_company's lead origin (its lead filter bar reads these); set only where CRM Lead has the field.
FORM_LABEL = "{0}: {1}"
# A Click-to-WhatsApp ad runs on Facebook (or Instagram): its source is "facebook", its medium "whatsapp".
CAMPAIGN_SOURCES = {MESSENGER: "facebook", INSTAGRAM: "instagram", WHATSAPP: "facebook"}
PLATFORM_LEAD_SOURCES = {INSTAGRAM: INSTAGRAM_LEAD_SOURCE, WHATSAPP: WHATSAPP_LEAD_SOURCE}
WHATSAPP_READ = "read"
WHATSAPP_FAILED = "failed"
AD_CAMPAIGN = "ad {0}"
# Stamps a capturer may write over; any other source was chosen on purpose and stays.
GENERIC_SOURCES = frozenset({"Web Form", "Website"})


class UnknownPage(Exception):
	pass


def system_time(timestamp_ms: int) -> datetime:
	"""A Meta timestamp (epoch ms) as the naive system-timezone datetime Frappe stores."""
	zone = ZoneInfo(get_system_timezone())
	return datetime.fromtimestamp(timestamp_ms / 1000, tz=UTC).astimezone(zone).replace(tzinfo=None)


# ---------------------------------------------------------------- events


def process_event(event_name: str) -> None:
	"""Process one stored webhook event (queued by the webhook, retried by the scheduler). Everything
	the event writes is undone to a savepoint if any part of it fails; the job runner (or
	``retry_pending``) commits."""
	event = frappe.get_doc(WEBHOOK_EVENT, event_name)
	if event.status != "Pending":
		return
	attempts = (event.attempts or 0) + 1
	frappe.db.savepoint(SAVEPOINT)
	try:
		for parsed in parse_payload(json.loads(event.payload)):
			handle(parsed)
	except Exception as error:
		frappe.db.rollback(save_point=SAVEPOINT)
		failed = attempts >= MAX_ATTEMPTS or isinstance(error, UnknownPage)
		frappe.db.set_value(
			WEBHOOK_EVENT,
			event_name,
			{
				"attempts": attempts,
				"status": "Failed" if failed else "Pending",
				"error": f"{type(error).__name__}: {error}"[:ERROR_CHARS],
			},
			update_modified=False,
		)
		if failed:
			frappe.log_error(
				title=f"Meta Messaging: event {event_name} failed",
				reference_doctype=WEBHOOK_EVENT,
				reference_name=event_name,
			)
		return
	frappe.db.set_value(
		WEBHOOK_EVENT,
		event_name,
		{"attempts": attempts, "status": "Processed", "processed_at": now_datetime(), "error": None},
		update_modified=False,
	)


def retry_pending() -> None:
	"""Scheduler: events still Pending a couple of minutes after they arrived (a job lost or failed),
	committed one by one."""
	cutoff = add_to_date(now_datetime(), minutes=-RETRY_AFTER_MINUTES)
	for name in frappe.get_all(
		WEBHOOK_EVENT,
		filters={"status": "Pending", "creation": ("<", cutoff)},
		pluck="name",
		order_by="creation asc",
	):
		process_event(name)
		frappe.db.commit()


def retry_failed(event_name: str) -> str:
	"""Put a Failed event back to Pending with a fresh attempt count and process it now (after its cause,
	such as a disabled channel, is fixed). Returns the status it ends in; a retryable failure stays Pending
	for ``retry_pending``."""
	if frappe.db.get_value(WEBHOOK_EVENT, event_name, "status") != "Failed":
		frappe.throw(_("Only a Failed event can be retried."))
	frappe.db.set_value(
		WEBHOOK_EVENT, event_name, {"status": "Pending", "attempts": 0, "error": None}, update_modified=False
	)
	process_event(event_name)
	return frappe.db.get_value(WEBHOOK_EVENT, event_name, "status")


def purge_events() -> None:
	"""Scheduler: delete processed events past the keep period. Failed and pending ones stay."""
	days = settings().keep_events_days
	if not days:
		return
	frappe.db.delete(WEBHOOK_EVENT, {"status": "Processed", "creation": ("<", add_days(now_datetime(), -days))})


def handle(event: Event) -> None:
	if isinstance(event, MessageEvent):
		record_message(*channel_for(event.page_id), event)
	elif isinstance(event, ReadEvent):
		record_read(channel_for(event.page_id)[0], event)
	elif isinstance(event, ReferralEvent):
		channel, platform = channel_for(event.page_id)
		remember_referral(conversation_for(channel, event.psid, platform), event.referral)
	elif isinstance(event, StatusEvent):
		record_status(channel_for(event.page_id)[0], event)
	elif isinstance(event, DeliveryEvent):
		return
	# UnhandledEvent: acknowledged, nothing to store.


def channel_for(account_id: str) -> tuple[str, str]:
	"""The enabled channel an event names, and the platform: a Messenger channel's Page ID is Messenger's, its
	Instagram Account ID Instagram's; a WhatsApp channel's Phone Number ID (its ``page_id``) WhatsApp's."""
	found = frappe.db.get_value(CHANNEL, {"page_id": account_id, "enabled": 1}, ["name", "platform"], as_dict=True)
	if found:
		return str(found.get("name")), WHATSAPP if found.get("platform") == WHATSAPP else MESSENGER
	channel = frappe.db.get_value(CHANNEL, {"instagram_account_id": account_id, "enabled": 1}, "name")
	if channel:
		return str(channel), INSTAGRAM
	raise UnknownPage(f"No enabled Meta Channel for Page, Instagram account or WhatsApp number {account_id}")


# ---------------------------------------------------------------- conversations and leads


def conversation_for(channel: str, psid: str, platform: str = MESSENGER, sender_name: str | None = None) -> Any:
	"""The person's conversation on the channel, made on first contact. WhatsApp names the person in the payload
	(``sender_name``); Messenger and Instagram names come from a profile lookup."""
	name = frappe.db.get_value(CONVERSATION, {"channel": channel, "participant_id": psid}, "name")
	if name:
		return frappe.get_doc(CONVERSATION, name)
	conversation = frappe.get_doc(
		{
			"doctype": CONVERSATION,
			"channel": channel,
			"platform": platform,
			"participant_id": psid,
			"participant_name": sender_name or participant_name(channel, psid, platform),
		}
	)
	conversation.flags.ignore_permissions = True
	conversation.insert()
	return conversation


def participant_name(channel: str, psid: str, platform: str = MESSENGER) -> str:
	if platform == WHATSAPP:
		# WhatsApp has no profile lookup: a person the payload didn't name stays unnamed.
		return unknown_name(psid, platform)
	if platform == INSTAGRAM:
		profile = profile_for(channel, psid, INSTAGRAM_PROFILE_FIELDS)
		username = profile.get("username")
		name = profile.get("name") or (f"@{username}" if username else "")
	else:
		profile = profile_for(channel, psid, PROFILE_FIELDS)
		name = " ".join(part for part in (profile.get("first_name"), profile.get("last_name")) if part)
	return name or unknown_name(psid, platform)


def profile_for(channel: str, psid: str, fields: tuple[str, ...]) -> dict[str, str]:
	if not settings().fetch_profiles:
		return {}
	try:
		return graph().user_profile(psid, channel_token(channel), fields)
	except GraphError as error:
		# Usually Business Asset User Profile Access not granted: the lead is created unnamed.
		frappe.log_error(title="Meta Messaging: profile lookup failed", message=error.message)
		return {}


def ensure_lead(conversation: Any) -> None:
	"""A new person gets a CRM Lead when Create Leads is on; otherwise the conversation waits unlinked."""
	if conversation.reference_name or not settings().create_leads:
		return
	platform = conversation.platform or MESSENGER
	name = conversation.participant_name or unknown_name(conversation.participant_id, platform)
	first, _sep, last = name.partition(" ")
	lead = frappe.get_doc(
		{
			"doctype": LEAD,
			"first_name": first,
			"last_name": last or None,
			# A WhatsApp ID is the person's number in international form, digits only.
			"mobile_no": f"+{conversation.participant_id}" if platform == WHATSAPP else None,
			"lead_owner": frappe.db.get_value(CHANNEL, conversation.channel, "lead_owner") or None,
			# Read-only and set once in crm_multi_company, so they go on before insert.
			**lead_origin(conversation),
		}
	)
	lead.source = lead_source(lead.get("source"), platform)
	lead.insert(ignore_permissions=True)
	conversation.reference_doctype = LEAD
	conversation.reference_name = lead.name
	conversation.flags.ignore_permissions = True
	conversation.save()


def lead_source(current: str | None, platform: str = MESSENGER) -> str:
	"""A Messenger lead's source: Settings → Lead Source (else "Facebook Messenger"); an Instagram lead's
	"Instagram", a WhatsApp lead's "WhatsApp". Made if missing. It goes only over an empty or generic stamp; a
	specific source already there (say "Referral") stays. That is the precedence every lead capturer follows (Frappe
	Development Manager, 2026-12-10)."""
	if current and current not in GENERIC_SOURCES:
		return current
	source = PLATFORM_LEAD_SOURCES.get(platform) or settings().lead_source or LEAD_SOURCE
	ensure_lead_source(source)
	return source


def lead_has_field(fieldname: str) -> bool:
	return bool(frappe.get_meta(LEAD).has_field(fieldname))


def lead_origin(conversation: Any) -> dict[str, str]:
	"""crm_multi_company's origin fields for a new lead from this conversation, each only where this site's
	CRM Lead has it (crm_multi_company is never imported)."""
	channel = frappe.db.get_value(
		CHANNEL, conversation.channel, ["page_name", "page_id", "business", "lead_type"], as_dict=True
	)
	referred = conversation.referral_source or conversation.referral_ref or conversation.referral_ad_id
	ad = conversation.referral_ad_id
	platform = conversation.platform or MESSENGER
	values = {
		"crm_business": channel.business,
		"cmc_lead_type": channel.lead_type,
		"cmc_form": FORM_LABEL.format(platform, channel.page_name or channel.page_id),
		"cmc_utm_campaign": conversation.referral_ref or (AD_CAMPAIGN.format(ad) if ad else None),
		"cmc_utm_source": CAMPAIGN_SOURCES[platform] if referred else None,
		"cmc_utm_medium": platform.lower() if referred else None,
	}
	return {field: value for field, value in values.items() if value and lead_has_field(field)}


def remember_referral(conversation: Any, referral: Referral | None) -> None:
	"""Keep where the conversation started until its lead is made; a lead's origin is written once."""
	if referral is None or conversation.reference_name:
		return
	values = {"referral_source": referral.source, "referral_ref": referral.ref, "referral_ad_id": referral.ad_id}
	conversation.update(values)
	frappe.db.set_value(CONVERSATION, conversation.name, values, update_modified=False)


# ---------------------------------------------------------------- messages


def message_exists(mid: str) -> bool:
	return bool(frappe.db.exists(COMMUNICATION, {"meta_message_id": mid}))


def record_message(channel: str, platform: str, event: MessageEvent) -> None:
	if message_exists(event.mid):
		return
	conversation = conversation_for(channel, event.psid, platform, event.sender_name)
	received = not event.is_echo
	if received:
		remember_referral(conversation, event.referral)
		ensure_lead(conversation)
	at = system_time(event.timestamp_ms)
	communication = frappe.get_doc(
		{
			"doctype": COMMUNICATION,
			"communication_type": "Communication",
			"communication_medium": CHAT_MEDIUM,
			"sent_or_received": "Received" if received else "Sent",
			"subject": _("{0}: {1}").format(_(conversation.platform or MESSENGER), conversation.participant_name),
			"content": render.message_html(event.text, event.attachments),
			"sender_full_name": conversation.participant_name if received else _("Page (Meta inbox)"),
			"communication_date": at,
			"delivery_status": None if received else "Sent",
			"reference_doctype": conversation.reference_doctype or None,
			"reference_name": conversation.reference_name or None,
			"meta_message_id": event.mid,
			"meta_conversation": conversation.name,
		}
	)
	communication.insert(ignore_permissions=True)
	if event.attachments:
		urls = store_attachments(communication, event.attachments, channel)
		communication.db_set("content", render.message_html(event.text, event.attachments, urls), update_modified=False)

	values: dict[str, Any] = {
		"last_message_at": at,
		"last_message_preview": (event.text or render.attachment_summary(event.attachments))[:PREVIEW_CHARS],
	}
	if received:
		values.update({"last_inbound_at": at, "unread": 1})
	frappe.db.set_value(CONVERSATION, conversation.name, values, update_modified=False)
	if received:
		notify(conversation, event.text or render.attachment_summary(event.attachments))
	publish(conversation)


def store_attachments(communication: Any, attachments: tuple[Attachment, ...], channel: str) -> tuple[str, ...]:
	"""Copy each downloadable attachment into a private File on the Communication (Meta's URLs expire; WhatsApp
	media is fetched by its id with the channel's token). A failed copy leaves that attachment as a label and is
	logged; it never loses the message."""
	config = settings()
	limit = (config.max_attachment_mb or 0) * BYTES_PER_MB
	urls: list[str] = []
	for index, attachment in enumerate(attachments):
		url = ""
		source = attachment.url or attachment.media_id
		if config.download_attachments and source and attachment.type in DOWNLOADABLE and limit:
			try:
				if attachment.media_id:
					download = graph().download_media(attachment.media_id, channel_token(channel), limit)
				else:
					download = graph().download(source, limit)
				file = frappe.get_doc(
					{
						"doctype": "File",
						"file_name": f"meta-{communication.name}-{index + 1}{extension(download.content_type)}",
						"attached_to_doctype": COMMUNICATION,
						"attached_to_name": communication.name,
						"is_private": 1,
						"content": download.content,
					}
				)
				file.insert(ignore_permissions=True)
				url = file.file_url
			except Exception as error:
				# Anything can go wrong here (Meta's CDN, the size limit, Frappe's EXIF stripping of an image
				# PIL can't read): the attachment stays a label, the message is kept.
				frappe.log_error(
					title="Meta Messaging: attachment not copied", message=f"{type(error).__name__}: {error}"
				)
		urls.append(url)
	return tuple(urls)


def extension(content_type: str | None) -> str:
	import mimetypes

	guessed = mimetypes.guess_extension((content_type or "").split(";")[0].strip()) if content_type else None
	return guessed or ""


def record_read(channel: str, event: ReadEvent) -> None:
	conversation = frappe.db.get_value(CONVERSATION, {"channel": channel, "participant_id": event.psid}, "name")
	if not conversation:
		return
	if event.watermark_ms is not None:
		read_at = system_time(event.watermark_ms)
	else:
		# Instagram names the message read: it and everything sent before it are read.
		read_at = frappe.db.get_value(
			COMMUNICATION, {"meta_message_id": event.mid, "meta_conversation": conversation}, "communication_date"
		)
		if not read_at:
			return
	frappe.db.set_value(
		COMMUNICATION,
		{
			"meta_conversation": conversation,
			"sent_or_received": "Sent",
			"read_by_recipient": 0,
			"communication_date": ("<=", read_at),
		},
		{"read_by_recipient": 1, "read_by_recipient_on": read_at, "delivery_status": "Read"},
		update_modified=False,
	)


def record_status(channel: str, event: StatusEvent) -> None:
	"""A WhatsApp status for a message the channel sent. A message sent from elsewhere (WhatsApp Manager, another
	app on the number) isn't on the timeline and is ignored."""
	sent = frappe.db.get_value(
		COMMUNICATION,
		{"meta_message_id": event.mid, "sent_or_received": "Sent"},
		["name", "meta_conversation"],
		as_dict=True,
	)
	if not sent or frappe.db.get_value(CONVERSATION, str(sent.get("meta_conversation")), "channel") != channel:
		return
	name = str(sent.get("name"))
	at = system_time(event.timestamp_ms)
	if event.status == WHATSAPP_READ:
		values = {"read_by_recipient": 1, "read_by_recipient_on": at, "delivery_status": "Read"}
		frappe.db.set_value(COMMUNICATION, name, values, update_modified=False)
	elif event.status == WHATSAPP_FAILED:
		frappe.db.set_value(COMMUNICATION, name, "delivery_status", "Error", update_modified=False)
		frappe.log_error(
			title="Meta Messaging: WhatsApp message not delivered",
			message=event.error or "",
			reference_doctype=COMMUNICATION,
			reference_name=name,
		)
	# "sent" and "delivered": nothing to change.


# ---------------------------------------------------------------- notifications


def recipients_for(conversation: Any) -> list[str]:
	if not conversation.reference_name:
		return []
	owner_field = "lead_owner" if conversation.reference_doctype == LEAD else "deal_owner"
	owner = frappe.db.get_value(conversation.reference_doctype, conversation.reference_name, owner_field)
	# The record's open assignments, read as CRM's crm.api.doc.get_assigned_users reads them (its return is untyped,
	# and this job needs no permission check on the record).
	assigned = frappe.get_all(
		"ToDo",
		filters={
			"reference_type": conversation.reference_doctype,
			"reference_name": conversation.reference_name,
			"status": ("not in", ("Closed", "Cancelled")),
		},
		pluck="allocated_to",
	)
	return list(dict.fromkeys(str(user) for user in (owner, *assigned) if user))


def notify(conversation: Any, text: str) -> None:
	from crm.fcrm.doctype.crm_notification.crm_notification import notify_user

	kind = (
		_("lead")
		if conversation.reference_doctype == LEAD
		else _("deal")
		if conversation.reference_doctype == DEAL
		else ""
	)
	if conversation.platform == INSTAGRAM:
		said = _("sent an Instagram message on {0}").format(kind)
	elif conversation.platform == WHATSAPP:
		said = _("sent a WhatsApp message on {0}").format(kind)
	else:
		said = _("sent a Messenger message on {0}").format(kind)
	notification_text = (
		'<div class="mb-2 leading-5 text-ink-gray-5">'
		f'<span class="font-medium text-ink-gray-9">{escape_html(conversation.participant_name or "")}</span> '
		f"<span>{escape_html(said)}</span> "
		f'<span class="font-medium text-ink-gray-9">{escape_html(conversation.reference_name or "")}</span>'
		"</div>"
	)
	for user in recipients_for(conversation):
		notify_user(
			{
				"owner": "Administrator",
				"assigned_to": user,
				"notification_type": NOTIFICATION_TYPE,
				"message": text[:PREVIEW_CHARS],
				"notification_text": notification_text,
				"reference_doctype": CONVERSATION,
				"reference_docname": conversation.name,
				"redirect_to_doctype": conversation.reference_doctype,
				"redirect_to_docname": conversation.reference_name,
			}
		)


def publish(conversation: Any) -> None:
	frappe.publish_realtime(
		REALTIME_EVENT,
		{
			"conversation": conversation.name,
			"reference_doctype": conversation.reference_doctype,
			"reference_name": conversation.reference_name,
		},
		after_commit=True,
	)
