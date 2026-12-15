# SPDX-License-Identifier: AGPL-3.0-or-later
"""How the conversations inbox answers on a Meta Channel: this channel's ``reply_window``, ``composer`` and ``send``
(hooks.py ``conversation_channels``). The inbox checks the user's role and access, refuses free text outside the
window with the window's note, and records the sent message under Meta's id.

On Messenger and Instagram a reply goes through the Page inside the 24-hour window, or, with Meta Messaging Settings →
Human Agent Replies on, inside 7 days as a ``HUMAN_AGENT``-tagged message (``window``).

On WhatsApp there is no tag: inside 24 hours a reply is free text, and at any time an approved template of the
channel can be sent (the composer's ``template`` choice), its parameters filled from the lead or deal
(``whatsapp.parameters``)."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, NoReturn

import frappe
from conversations.registry import Extra, Option, Sent, Window
from frappe import _
from frappe.utils import now_datetime
from meta_messaging import whatsapp
from meta_messaging.common import CHANNEL, MESSENGER, WHATSAPP, WHATSAPP_TEMPLATE, channel_token, graph, settings
from meta_messaging.graph import GraphError
from meta_messaging.templates import fill
from meta_messaging.window import HUMAN_AGENT, send_mode, window_closes_at

if TYPE_CHECKING:
	from conversations.conversations.doctype.conversation.conversation import Conversation
	from frappe.database.database import Row

TEMPLATE = "template"


def tagged(conversation: Conversation) -> bool:
	"""Whether Human Agent replies apply: on Messenger and Instagram with the setting on; WhatsApp has templates."""
	return bool(settings().human_agent_replies) and conversation.platform != WHATSAPP


def last_inbound(conversation: Conversation) -> datetime | None:
	"""When the person last wrote: a datetime from the database, or Frappe's YYYY-MM-DD HH:MM:SS text."""
	at = conversation.last_inbound_at
	return datetime.fromisoformat(str(at)) if at else None


def reply_window(conversation: Conversation) -> Window:
	"""Whether free text can go now, until when, and what the thread says once it can't."""
	human_agent = tagged(conversation)
	last = last_inbound(conversation)
	open_now = send_mode(last, now_datetime(), human_agent) is not None
	if conversation.platform == WHATSAPP and channel_templates(conversation.channel_name):
		note = _("The 24-hour window is closed: send an approved WhatsApp template.")
	elif human_agent:
		note = _("The 7-day human agent reply window is closed. They have to message the Page again first.")
	else:
		note = _("The 24-hour reply window is closed. They have to message the Page again first.")
	return Window(open=open_now, closes_at=window_closes_at(last, human_agent), closed_note=note)


def composer(conversation: Conversation, _window: Window) -> list[Extra]:
	"""On WhatsApp, the channel's approved templates, sendable at any time."""
	if conversation.platform != WHATSAPP:
		return []
	rows = channel_templates(conversation.channel_name)
	if not rows:
		return []
	options = [Option(f"{row.get('template_name')} ({row.get('language')})", str(row.get("name"))) for row in rows]
	return [Extra(TEMPLATE, _("Template"), tuple(options))]


def channel_templates(channel: str) -> list[Row]:
	"""A WhatsApp channel's approved templates, for the reply dialog's picker."""
	return frappe.get_all(
		WHATSAPP_TEMPLATE,
		filters={"parent": channel, "parenttype": CHANNEL, "parentfield": whatsapp.TEMPLATES_FIELD},
		fields=["name", "template_name", "language"],
		order_by="idx asc",
	)


def send(conversation: Conversation, text: str, extras: dict[str, str]) -> Sent:
	"""Free text, or on WhatsApp an approved template (``extras["template"]``: its row on the channel)."""
	template = extras.get(TEMPLATE)
	if conversation.platform == WHATSAPP:
		return send_whatsapp(conversation, text, template)
	if template:
		frappe.throw(
			_("Templates are WhatsApp's; reply to a {0} conversation with text").format(_(conversation.platform))
		)
	return Sent(send_page_message(conversation, text), text)


def refused(conversation: Conversation, error: GraphError) -> NoReturn:
	frappe.log_error(title="Meta Messaging: send failed", message=f"{error.code}/{error.subcode}: {error.message}")
	frappe.throw(_("{0} refused the message: {1}").format(_(conversation.platform or MESSENGER), error.message))


def send_page_message(conversation: Conversation, text: str) -> str:
	"""Messenger or Instagram, through the Page: a standard reply inside 24 hours, else (the inbox has checked the
	window) one tagged as a human agent's."""
	mode = send_mode(last_inbound(conversation), now_datetime(), tagged(conversation))
	channel = conversation.channel_name
	page_id = str(frappe.db.get_value(CHANNEL, channel, "page_id"))
	tag = HUMAN_AGENT if mode == HUMAN_AGENT else None
	try:
		return graph().send_text(page_id, channel_token(channel), conversation.participant_id, text, tag=tag).message_id
	except GraphError as error:
		refused(conversation, error)


def send_whatsapp(conversation: Conversation, text: str, template: str | None) -> Sent:
	"""A WhatsApp template (any time) or free text (inside 24 hours: the inbox has checked the window)."""
	channel = conversation.channel_name
	phone_id = str(frappe.db.get_value(CHANNEL, channel, "page_id"))
	token = channel_token(channel)
	client = graph()
	if template:
		row = whatsapp.template_row(channel, template)
		values = whatsapp.parameters(row, str(conversation.reference_doctype), str(conversation.reference_name))
		sent = fill(row.body or "", values) or row.template_name
		try:
			result = client.send_whatsapp_template(
				phone_id, token, conversation.participant_id, row.template_name, row.language, values
			)
		except GraphError as error:
			refused(conversation, error)
		return Sent(result.message_id, sent)
	try:
		return Sent(client.send_whatsapp_text(phone_id, token, conversation.participant_id, text).message_id, text)
	except GraphError as error:
		refused(conversation, error)
