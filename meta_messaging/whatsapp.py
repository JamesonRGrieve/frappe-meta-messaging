# SPDX-License-Identifier: AGPL-3.0-or-later
"""WhatsApp channels' message templates: synced from the WhatsApp Business Account, and filled from a lead or deal.

Outside the 24-hour customer service window WhatsApp delivers only an approved template. A WhatsApp Meta Channel
keeps the account's approved templates this app can send (``templates.sendable``) as rows of Meta WhatsApp Template,
synced daily and by the channel's Sync Templates button. Each row names, in Parameter Fields, the CRM Lead or Deal
field that fills each of its body's parameters; a sync keeps that mapping for a template whose parameter count is
unchanged. A send takes the values from the conversation's lead or deal, never from text typed at send time."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

import frappe
from frappe import _
from meta_messaging.common import CHANNEL, WHATSAPP, channel_token, graph
from meta_messaging.graph import GraphError
from meta_messaging.templates import sendable

if TYPE_CHECKING:
	from meta_messaging.meta_messaging.doctype.meta_channel.meta_channel import MetaChannel
	from meta_messaging.meta_messaging.doctype.meta_whatsapp_template.meta_whatsapp_template import (
		MetaWhatsAppTemplate,
	)

TEMPLATES_FIELD = "whatsapp_templates"


def sync_templates(channel_name: str) -> int:
	"""Replace the channel's templates with the account's current sendable ones; returns how many there are."""
	channel = cast("MetaChannel", frappe.get_doc(CHANNEL, channel_name))
	if channel.platform != WHATSAPP:
		frappe.throw(_("Only a WhatsApp channel has message templates"))
	try:
		listed = graph().message_templates(str(channel.whatsapp_business_account_id), channel_token(channel_name))
	except GraphError as error:
		frappe.throw(_("WhatsApp refused the template list: {0}").format(error.message))
	mapped = {(row.template_name, row.language): row for row in channel.whatsapp_templates}
	rows: list[dict[str, Any]] = []
	for template in filter(None, map(sendable, listed)):
		before = mapped.get((template.name, template.language))
		keep = before is not None and before.parameter_count == template.parameter_count
		rows.append(
			{
				"template_name": template.name,
				"language": template.language,
				"category": template.category,
				"parameter_count": template.parameter_count,
				"body": template.body,
				"parameter_fields": before.parameter_fields if before is not None and keep else None,
			}
		)
	channel.set(TEMPLATES_FIELD, rows)
	channel.save(ignore_permissions=True)
	return len(rows)


def sync_all_templates() -> None:
	"""Scheduler (daily): every enabled WhatsApp channel's templates, each committed on its own; one failing is
	logged and the rest still sync."""
	for name in frappe.get_all(CHANNEL, filters={"platform": WHATSAPP, "enabled": 1}, pluck="name"):
		try:
			sync_templates(name)
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title=f"Meta Messaging: WhatsApp templates of {name} not synced")
		else:
			frappe.db.commit()


def template_row(channel_name: str, row_name: str) -> MetaWhatsAppTemplate:
	channel = cast("MetaChannel", frappe.get_doc(CHANNEL, channel_name))
	for row in channel.whatsapp_templates:
		if row.name == row_name:
			return row
	frappe.throw(_("That template isn't one of this channel's approved WhatsApp templates"))


def parameters(row: MetaWhatsAppTemplate, reference_doctype: str, reference_name: str) -> list[str]:
	"""The template's parameter values, from the fields its row names on the lead or deal."""
	fields = row.field_list()
	if len(fields) != row.parameter_count:
		frappe.throw(
			_("Template {0} takes {1} parameters: name the lead or deal fields for them on its Meta Channel").format(
				row.template_name, row.parameter_count
			)
		)
	meta = frappe.get_meta(reference_doctype)
	values: list[str] = []
	for field in fields:
		if not meta.has_field(field):
			frappe.throw(
				_("Template {0} uses {1}, which a {2} doesn't have").format(
					row.template_name, field, _(reference_doctype)
				)
			)
		value = frappe.db.get_value(reference_doctype, reference_name, field)
		if value is None or str(value).strip() == "":
			frappe.throw(
				_("Template {0} needs {1}, which is empty on {2}").format(
					row.template_name, _(meta.get_label(field) or field), reference_name
				)
			)
		values.append(str(value).strip())
	return values
