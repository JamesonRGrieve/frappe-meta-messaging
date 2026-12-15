# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the CRM's Messenger button calls: a lead or deal's conversations as threads, and replies.

Only sales roles with access to the lead or deal see or answer its conversations. A reply is sent only
inside the 24-hour window, or, with Meta Messaging Settings → Human Agent Replies on, inside 7 days as a
``HUMAN_AGENT``-tagged message (``window``); outside it the API refuses with the reason. The sent message is
recorded under Meta's message id, so its echo (which may arrive before this request commits) is not
recorded twice: whichever insert comes second finds the first.

On WhatsApp there is no tag: inside 24 hours a reply is free text, and at any time an approved template of the
channel can be sent, its parameters filled from the lead or deal (``whatsapp.parameters``). Outside 24 hours free
text is refused."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, NoReturn, cast

import frappe
from frappe import _
from frappe.utils import get_datetime, get_fullname, now_datetime
from meta_messaging import render, whatsapp
from meta_messaging.common import (
	CHANNEL,
	CHAT_MEDIUM,
	COMMUNICATION,
	CONVERSATION,
	DEAL,
	LEAD,
	MESSENGER,
	PREVIEW_CHARS,
	SALES_ROLES,
	WHATSAPP,
	WHATSAPP_TEMPLATE,
	channel_token,
	graph,
	settings,
)
from meta_messaging.graph import GraphError
from meta_messaging.inbound import publish
from meta_messaging.templates import fill
from meta_messaging.window import HUMAN_AGENT, send_mode, window_closes_at

if TYPE_CHECKING:
	from frappe.database.database import Row
	from meta_messaging.meta_messaging.doctype.meta_conversation.meta_conversation import MetaConversation

THREAD_MESSAGES = 50


def require_sales_role() -> None:
	if not set(SALES_ROLES) & set(frappe.get_roles()):
		frappe.throw(_("Only sales users can use Meta conversations"), frappe.PermissionError)


def require_access(doctype: str, name: str, permtype: str) -> None:
	if doctype not in (LEAD, DEAL):
		frappe.throw(_("Meta conversations belong to leads and deals"))
	if not frappe.has_permission(doctype, permtype, name):
		frappe.throw(_("Not permitted"), frappe.PermissionError)


def conversations_for(reference_doctype: str, reference_name: str) -> list[str]:
	"""Conversations on the lead or deal, and for a deal those still on the lead it came from."""
	references = [(reference_doctype, reference_name)]
	if reference_doctype == DEAL:
		lead = frappe.db.get_value(DEAL, reference_name, "lead")
		if lead:
			references.append((LEAD, lead))
	names: list[str] = []
	for doctype, name in references:
		names += frappe.get_all(
			CONVERSATION,
			filters={"reference_doctype": doctype, "reference_name": name},
			pluck="name",
			order_by="last_message_at desc",
		)
	return names


@frappe.whitelist()
def has_conversations(reference_doctype: str, reference_name: str) -> bool:
	require_sales_role()
	require_access(reference_doctype, reference_name, "read")
	return bool(conversations_for(reference_doctype, reference_name))


@frappe.whitelist()
def get_threads(reference_doctype: str, reference_name: str) -> list[dict[str, Any]]:
	"""Each conversation's latest messages as HTML, whether it can be answered, until when, and on WhatsApp the
	channel's approved templates. Opening them marks them read."""
	require_sales_role()
	require_access(reference_doctype, reference_name, "read")
	now = now_datetime()
	human_agent = bool(settings().human_agent_replies)
	threads = []
	for name in conversations_for(reference_doctype, reference_name):
		conversation = cast("MetaConversation", frappe.get_doc(CONVERSATION, name))
		messages = frappe.get_all(
			COMMUNICATION,
			filters={"meta_conversation": name},
			fields=["sent_or_received", "sender_full_name", "communication_date", "content", "read_by_recipient"],
			order_by="communication_date desc",
			limit=THREAD_MESSAGES,
		)
		lines = [
			render.ThreadLine(
				received=m.sent_or_received == "Received",
				who=m.sender_full_name or "",
				at=m.communication_date,
				html=m.content or "",
				read=bool(m.read_by_recipient),
			)
			for m in reversed(messages)
		]
		on_whatsapp = conversation.platform == WHATSAPP
		# The Human Agent tag is Messenger's and Instagram's; WhatsApp has templates instead.
		tagged = human_agent and not on_whatsapp
		last_inbound = get_datetime(conversation.last_inbound_at) if conversation.last_inbound_at else None
		open_now = send_mode(last_inbound, now, tagged) is not None
		closes = window_closes_at(last_inbound, tagged)
		templates = channel_templates(conversation.channel) if on_whatsapp else []
		threads.append(
			{
				"name": name,
				"participant_name": conversation.participant_name,
				"platform": conversation.platform or MESSENGER,
				"can_reply": open_now,
				"templates": templates,
				"html": render.thread_html(lines, open_now, closes, tagged, bool(templates)),
			}
		)
		if conversation.unread:
			frappe.db.set_value(CONVERSATION, name, "unread", 0, update_modified=False)
	return threads


def channel_templates(channel: str) -> list[Row]:
	"""A WhatsApp channel's approved templates, for the reply dialog's picker."""
	return frappe.get_all(
		WHATSAPP_TEMPLATE,
		filters={"parent": channel, "parenttype": CHANNEL, "parentfield": whatsapp.TEMPLATES_FIELD},
		fields=["name", "template_name", "language", "parameter_count", "body"],
		order_by="idx asc",
	)


@frappe.whitelist(methods=["POST"])
def send_message(conversation: str, text: str | None = None, template: str | None = None) -> dict[str, str]:
	"""Send free text, or on WhatsApp an approved template (``template``: its row on the channel)."""
	require_sales_role()
	text = (text or "").strip()
	if not text and not template:
		frappe.throw(_("Write a message first"))
	doc = cast("MetaConversation", frappe.get_doc(CONVERSATION, conversation))
	if not doc.reference_name:
		frappe.throw(_("Link this conversation to a lead or deal before replying"))
	require_access(doc.reference_doctype, doc.reference_name, "write")
	if not settings().enabled:
		frappe.throw(_("Meta Messaging is turned off in Meta Messaging Settings"))
	if doc.platform == WHATSAPP:
		mid, sent = send_whatsapp(doc, text, template)
	elif template:
		frappe.throw(_("Templates are WhatsApp's; reply to a {0} conversation with text").format(_(doc.platform)))
	else:
		mid, sent = send_page_message(doc, text), text
	record_sent(doc, mid, sent)
	return {"message_id": mid}


def refused(doc: Any, error: GraphError) -> NoReturn:
	frappe.log_error(title="Meta Messaging: send failed", message=f"{error.code}/{error.subcode}: {error.message}")
	frappe.throw(_("{0} refused the message: {1}").format(_(doc.platform or MESSENGER), error.message))


def send_page_message(doc: Any, text: str) -> str:
	"""Messenger or Instagram, through the Page: inside 24 hours, or tagged as a human agent's inside 7 days."""
	human_agent = bool(settings().human_agent_replies)
	mode = send_mode(doc.last_inbound_at, now_datetime(), human_agent)
	if mode is None:
		window = _("7-day human agent") if human_agent else _("24-hour")
		frappe.throw(
			_("The {0} reply window has closed. {1} has to message the Page again first.").format(
				window, doc.participant_name
			)
		)
	page_id = str(frappe.db.get_value(CHANNEL, doc.channel, "page_id"))
	tag = HUMAN_AGENT if mode == HUMAN_AGENT else None
	try:
		return graph().send_text(page_id, channel_token(doc.channel), doc.participant_id, text, tag=tag).message_id
	except GraphError as error:
		refused(doc, error)


def send_whatsapp(doc: Any, text: str, template: str | None) -> tuple[str, str]:
	"""A WhatsApp template (any time) or free text (inside 24 hours). Returns the wamid and the text as sent."""
	phone_id = str(frappe.db.get_value(CHANNEL, doc.channel, "page_id"))
	token = channel_token(doc.channel)
	client = graph()
	if template:
		row = whatsapp.template_row(doc.channel, template)
		values = whatsapp.parameters(row, doc.reference_doctype, doc.reference_name)
		sent = fill(row.body or "", values) or row.template_name
		try:
			result = client.send_whatsapp_template(
				phone_id, token, doc.participant_id, row.template_name, row.language, values
			)
		except GraphError as error:
			refused(doc, error)
		return result.message_id, sent
	if send_mode(doc.last_inbound_at, now_datetime()) is None:
		frappe.throw(
			_("The 24-hour window has closed: send {0} an approved WhatsApp template instead.").format(
				doc.participant_name
			)
		)
	try:
		return client.send_whatsapp_text(phone_id, token, doc.participant_id, text).message_id, text
	except GraphError as error:
		refused(doc, error)


def recorded(mid: str) -> str | None:
	"""The Communication already holding this Meta message id (its echo), if any."""
	return frappe.db.get_value(COMMUNICATION, {"meta_message_id": mid}, "name")


def record_sent(conversation: Any, mid: str, text: str) -> None:
	at = now_datetime()
	user = frappe.session.user
	values = {
		# Communication stores the sender as an address (Administrator's is its email), on insert and on a claimed echo.
		"sender": frappe.db.get_value("User", user, "email") or user,
		"sender_full_name": get_fullname(user),
		"content": render.message_html(text, ()),
	}
	existing = recorded(mid)
	if existing:
		# The echo landed first: claim it for the user who sent it.
		frappe.db.set_value(COMMUNICATION, existing, values, update_modified=False)
	else:
		try:
			frappe.get_doc(
				{
					"doctype": COMMUNICATION,
					"communication_type": "Communication",
					"communication_medium": CHAT_MEDIUM,
					"sent_or_received": "Sent",
					"subject": _("{0}: {1}").format(
						_(conversation.platform or MESSENGER), conversation.participant_name
					),
					"communication_date": at,
					"delivery_status": "Sent",
					"reference_doctype": conversation.reference_doctype,
					"reference_name": conversation.reference_name,
					"meta_message_id": mid,
					"meta_conversation": conversation.name,
					**values,
				}
			).insert(ignore_permissions=True)
		except frappe.DuplicateEntryError, frappe.UniqueValidationError:
			# The echo committed between the check and the insert.
			frappe.db.set_value(COMMUNICATION, {"meta_message_id": mid}, values, update_modified=False)
	frappe.db.set_value(
		CONVERSATION,
		conversation.name,
		{"last_message_at": at, "last_message_preview": text[:PREVIEW_CHARS]},
		update_modified=False,
	)
	publish(conversation)
