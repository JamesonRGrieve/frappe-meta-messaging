# SPDX-License-Identifier: AGPL-3.0-or-later
"""Meta webhook payloads → the conversations inbox (``conversations.inbound``).

The webhook stores each verified body as a conversations Inbound Event for the Meta Channel doctype; the inbox
processes it in one savepoint through ``process`` (this channel's registration in hooks.py), so every message in it
lands or none does. This module only turns Meta's events into the inbox's terms:

- A message (``MessageEvent``) → ``conversations.message.Message`` on the Meta Channel the event names, with the
  platform it came on. Messenger and Instagram name the person by a profile lookup made on first contact (Settings →
  Fetch Names from Meta); WhatsApp names them in the payload. An echo (the Page's own message, sent from Meta's
  inbox) is recorded as Sent unless the CRM sent it itself.
- A new lead's source is "Facebook Messenger", "Instagram" or "WhatsApp"; a WhatsApp lead gets the person's number
  as its mobile number.
- A referral (an m.me link, a Click-to-Messenger or Click-to-WhatsApp ad, a Get Started tap from one, or a message
  from an ad) is the conversation's origin, with campaign source "facebook" (Instagram's: "instagram").
- A read receipt marks what was sent up to its watermark read (on Instagram, up to the message read); a WhatsApp
  status marks a sent message read or failed.
- An event naming no enabled Meta Channel can never succeed: it fails at once (``NotRetryable``).
- Deliveries and every other event kind are acknowledged and not stored."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import frappe
from conversations import inbound
from conversations.common import unknown_name
from conversations.message import Attachment, Download, Fetcher, Message, Origin
from frappe import _
from frappe.utils import get_system_timezone
from meta_messaging import events, render
from meta_messaging.common import (
	CHANNEL,
	INSTAGRAM,
	INSTAGRAM_LEAD_SOURCE,
	LEAD_SOURCE,
	MESSENGER,
	WHATSAPP,
	WHATSAPP_LEAD_SOURCE,
	channel_token,
	graph,
	settings,
)
from meta_messaging.events import (
	Event,
	MessageEvent,
	ReadEvent,
	Referral,
	ReferralEvent,
	StatusEvent,
	parse_payload,
	summary,
)
from meta_messaging.graph import INSTAGRAM_PROFILE_FIELDS, PROFILE_FIELDS, GraphError

# A Click-to-WhatsApp ad runs on Facebook (or Instagram): its source is "facebook", its medium "whatsapp".
CAMPAIGN_SOURCES = {MESSENGER: "facebook", INSTAGRAM: "instagram", WHATSAPP: "facebook"}
LEAD_SOURCES = {MESSENGER: LEAD_SOURCE, INSTAGRAM: INSTAGRAM_LEAD_SOURCE, WHATSAPP: WHATSAPP_LEAD_SOURCE}
URL_MARK = "://"


def system_time(timestamp_ms: int) -> datetime:
	"""A Meta timestamp (epoch ms) as the naive system-timezone datetime Frappe stores."""
	zone = ZoneInfo(get_system_timezone())
	return datetime.fromtimestamp(timestamp_ms / 1000, tz=UTC).astimezone(zone).replace(tzinfo=None)


def process(payload: str) -> None:
	"""The channel's ``process``: one stored webhook body, every event in it."""
	for parsed in parse_payload(json.loads(payload)):
		handle(parsed)


def title(payload: str) -> str:
	"""The channel's ``title`` for an Inbound Event: "<object/event kinds> · <channel>", e.g. "page/message ·
	Northwind Outdoor (Messenger)". A payload that isn't JSON still gets one."""
	try:
		parsed = json.loads(payload)
	except ValueError:
		parsed = None
	kind, pages, kinds = summary(parsed)
	what = "/".join(part for part in (kind, ", ".join(kinds)) if part) or _("unreadable")
	page = ", ".join(page_label(page_id) for page_id in pages) or _("no Page")
	return f"{what} · {page}"


def page_label(account_id: str) -> str:
	"""The channel an entry's ID names (a Page ID, a WhatsApp Phone Number ID or an Instagram account ID), else the ID
	itself."""
	return str(
		frappe.db.get_value(CHANNEL, {"page_id": account_id}, "title")
		or frappe.db.get_value(CHANNEL, {"instagram_account_id": account_id}, "title")
		or account_id
	)


def handle(event: Event) -> None:
	if isinstance(event, MessageEvent):
		channel, platform = channel_for(event.page_id)
		inbound.record_message(
			message(channel, platform, event), lookup(channel, event.psid, platform), fetcher(channel)
		)
	elif isinstance(event, ReadEvent):
		read_at = system_time(event.watermark_ms) if event.watermark_ms is not None else None
		inbound.record_read(CHANNEL, channel_for(event.page_id)[0], event.psid, read_at, event.mid)
	elif isinstance(event, ReferralEvent):
		channel, platform = channel_for(event.page_id)
		conversation = inbound.conversation_for(
			CHANNEL, channel, event.psid, platform, lookup(channel, event.psid, platform)
		)
		inbound.remember_origin(conversation, origin(event.referral, platform))
	elif isinstance(event, StatusEvent):
		channel = channel_for(event.page_id)[0]
		at = system_time(event.timestamp_ms)
		inbound.record_status(CHANNEL, channel, event.mid, event.status, at, event.error)
	# DeliveryEvent and UnhandledEvent: acknowledged, nothing to store.


def channel_for(account_id: str) -> tuple[str, str]:
	"""The enabled channel an event names, and the platform: a Messenger channel's Page ID is Messenger's, its
	Instagram Account ID Instagram's; a WhatsApp channel's Phone Number ID (its ``page_id``) WhatsApp's."""
	found = frappe.db.get_value(CHANNEL, {"page_id": account_id, "enabled": 1}, ["name", "platform"], as_dict=True)
	if found:
		return str(found.get("name")), WHATSAPP if found.get("platform") == WHATSAPP else MESSENGER
	channel = frappe.db.get_value(CHANNEL, {"instagram_account_id": account_id, "enabled": 1}, "name")
	if channel:
		return str(channel), INSTAGRAM
	raise inbound.NotRetryable(f"No enabled Meta Channel for Page, Instagram account or WhatsApp number {account_id}")


def message(channel: str, platform: str, event: MessageEvent) -> Message:
	return Message(
		channel_doctype=CHANNEL,
		channel_name=channel,
		platform=platform,
		participant_id=event.psid,
		message_id=event.mid,
		at=system_time(event.timestamp_ms),
		text=event.text,
		attachments=tuple(attachment(part) for part in event.attachments),
		received=not event.is_echo,
		participant_name=event.sender_name,
		origin=origin(event.referral, platform),
		# A WhatsApp ID is the person's number in international form, digits only.
		mobile_no=f"+{event.psid}" if platform == WHATSAPP else None,
		lead_source=LEAD_SOURCES[platform],
		sender_label=_("Page (Meta inbox)"),
	)


def attachment(part: events.Attachment) -> Attachment:
	"""Meta's attachment as the inbox's: its label, and its file's URL or (WhatsApp) media id."""
	return Attachment(type=part.type, label=render.attachment_label(part), source=part.url or part.media_id)


def origin(referral: Referral | None, platform: str) -> Origin | None:
	if referral is None:
		return None
	return Origin(
		source=referral.source, ref=referral.ref, ad_id=referral.ad_id, campaign_source=CAMPAIGN_SOURCES[platform]
	)


def fetcher(channel: str) -> Fetcher:
	"""Downloads an attachment: a Messenger or Instagram CDN URL as it is, a WhatsApp media id with the channel's
	token."""

	def fetch(part: Attachment, limit: int) -> Download:
		source = part.source or ""
		if URL_MARK in source:
			got = graph().download(source, limit)
		else:
			got = graph().download_media(source, channel_token(channel), limit)
		return Download(got.content, got.content_type)

	return fetch


def lookup(channel: str, psid: str, platform: str) -> Callable[[], str | None]:
	"""The person's name, asked of Meta only when the inbox makes their conversation."""
	return lambda: participant_name(channel, psid, platform)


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
