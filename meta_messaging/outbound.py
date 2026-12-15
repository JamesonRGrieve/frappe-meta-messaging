# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the CRM's Messenger button calls: a lead or deal's conversations as threads, and replies.

Only sales roles with access to the lead or deal see or answer its conversations. A reply is sent only
inside the 24-hour window, or, with Meta Messaging Settings → Human Agent Replies on, inside 7 days as a
``HUMAN_AGENT``-tagged message (``window``); outside it the API refuses with the reason. The sent message is
recorded under Meta's message id, so its echo (which may arrive before this request commits) is not
recorded twice: whichever insert comes second finds the first."""

from __future__ import annotations

from typing import Any

import frappe
from frappe import _
from frappe.utils import get_fullname, now_datetime
from meta_messaging import render
from meta_messaging.common import (
	CHAT_MEDIUM,
	COMMUNICATION,
	CONVERSATION,
	DEAL,
	LEAD,
	PREVIEW_CHARS,
	SALES_ROLES,
	channel_token,
	graph,
	settings,
)
from meta_messaging.graph import GraphError
from meta_messaging.inbound import publish
from meta_messaging.window import HUMAN_AGENT, send_mode, window_closes_at

THREAD_MESSAGES = 50


def require_sales_role() -> None:
	if not set(SALES_ROLES) & set(frappe.get_roles()):
		frappe.throw(_("Only sales users can use Messenger"), frappe.PermissionError)


def require_access(doctype: str, name: str, permtype: str) -> None:
	if doctype not in (LEAD, DEAL):
		frappe.throw(_("Messenger conversations belong to leads and deals"))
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
	"""Each conversation's latest messages as HTML, whether it can be answered, and until when.
	Opening them marks them read."""
	require_sales_role()
	require_access(reference_doctype, reference_name, "read")
	now = now_datetime()
	human_agent = bool(settings().human_agent_replies)
	threads = []
	for name in conversations_for(reference_doctype, reference_name):
		conversation = frappe.get_doc(CONVERSATION, name)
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
		open_now = send_mode(conversation.last_inbound_at, now, human_agent) is not None
		closes = window_closes_at(conversation.last_inbound_at, human_agent)
		threads.append(
			{
				"name": name,
				"participant_name": conversation.participant_name,
				"can_reply": open_now,
				"html": render.thread_html(lines, open_now, closes, human_agent),
			}
		)
		if conversation.unread:
			frappe.db.set_value(CONVERSATION, name, "unread", 0, update_modified=False)
	return threads


@frappe.whitelist(methods=["POST"])
def send_message(conversation: str, text: str) -> dict[str, str]:
	require_sales_role()
	text = (text or "").strip()
	if not text:
		frappe.throw(_("Write a message first"))
	doc = frappe.get_doc(CONVERSATION, conversation)
	if not doc.reference_name:
		frappe.throw(_("Link this conversation to a lead or deal before replying"))
	require_access(doc.reference_doctype, doc.reference_name, "write")
	if not settings().enabled:
		frappe.throw(_("Meta Messaging is turned off in Meta Messaging Settings"))
	human_agent = bool(settings().human_agent_replies)
	mode = send_mode(doc.last_inbound_at, now_datetime(), human_agent)
	if mode is None:
		window = _("7-day human agent") if human_agent else _("24-hour")
		frappe.throw(
			_("The {0} reply window has closed. {1} has to message the Page again first.").format(
				window, doc.participant_name
			)
		)

	page_id = frappe.db.get_value("Meta Channel", doc.channel, "page_id")
	tag = HUMAN_AGENT if mode == HUMAN_AGENT else None
	try:
		result = graph().send_text(page_id, channel_token(doc.channel), doc.participant_id, text, tag=tag)
	except GraphError as error:
		frappe.log_error(title="Meta Messaging: send failed", message=f"{error.code}/{error.subcode}: {error.message}")
		frappe.throw(_("Messenger refused the message: {0}").format(error.message))

	record_sent(doc, result.message_id, text)
	return {"message_id": result.message_id}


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
					"subject": _("Messenger: {0}").format(conversation.participant_name),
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
