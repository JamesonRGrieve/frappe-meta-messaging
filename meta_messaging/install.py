# SPDX-License-Identifier: AGPL-3.0-or-later
"""Install and migrate (idempotent): Communication's Messenger fields, the Facebook Messenger lead
source, the Messenger CRM notification type, settings defaults, and the CRM form scripts that add the
Messenger button to leads and deals.

The form scripts are owned by this app: each migrate rewrites them from ``crm_form_script.js``."""

from __future__ import annotations

from pathlib import Path

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields
from frappe.custom.doctype.property_setter.property_setter import make_property_setter

from meta_messaging.common import COMMUNICATION, CONVERSATION, DEAL, LEAD, LEAD_SOURCE, NOTIFICATION_TYPE, SETTINGS

FORM_SCRIPT = "CRM Form Script"
FORM_SCRIPT_SOURCE = Path(__file__).with_name("crm_form_script.js")
FORM_SCRIPTS = {LEAD: "Meta Messaging: Lead", DEAL: "Meta Messaging: Deal"}
# Uninstall removes only the Custom Fields and Property Setters tagged with the app's module.
MODULE = "Meta Messaging"

CUSTOM_FIELDS = {
	COMMUNICATION: [
		{
			"fieldname": "meta_message_id",
			"fieldtype": "Data",
			"label": "Meta Message ID",
			"insert_after": "message_id",
			"module": MODULE,
			"read_only": 1,
			"unique": 1,
			"no_copy": 1,
		},
		{
			"fieldname": "meta_conversation",
			"fieldtype": "Link",
			"label": "Meta Conversation",
			"options": CONVERSATION,
			"insert_after": "meta_message_id",
			"module": MODULE,
			"read_only": 1,
			"search_index": 1,
			"no_copy": 1,
		},
	]
}


def after_install() -> None:
	ensure()


def after_migrate() -> None:
	ensure()


def before_uninstall() -> None:
	"""The form scripts call this app's methods, so they go with it; leads keep their lead source."""
	for name in FORM_SCRIPTS.values():
		frappe.delete_doc(FORM_SCRIPT, name, ignore_permissions=True, ignore_missing=True)


def ensure() -> None:
	create_custom_fields(CUSTOM_FIELDS, update=True)
	ensure_lead_source()
	ensure_notification_type()
	ensure_settings()
	ensure_form_scripts()


def ensure_lead_source(source: str = LEAD_SOURCE) -> None:
	if not frappe.db.exists("CRM Lead Source", source):
		frappe.get_doc({"doctype": "CRM Lead Source", "source_name": source}).insert(ignore_permissions=True)


def ensure_notification_type() -> None:
	options = (frappe.get_meta("CRM Notification").get_options("type") or "").split("\n")
	if NOTIFICATION_TYPE not in options:
		make_property_setter(
			"CRM Notification",
			"type",
			"options",
			"\n".join([*options, NOTIFICATION_TYPE]),
			"Text",
			validate_fields_for_doctype=False,
		)
		# Ours when no other app's module owns it already, so uninstall takes the option away with the app.
		frappe.db.set_value(
			"Property Setter",
			{"doc_type": "CRM Notification", "field_name": "type", "property": "options", "module": ("is", "not set")},
			"module",
			MODULE,
		)


def ensure_settings() -> None:
	"""Fill any setting that was never saved with its default. The lead source has no doctype default: Frappe
	saves every single with its defaults when an app is installed, before ``after_install`` has created the
	Lead Source a default would link to."""
	settings = frappe.get_single(SETTINGS)
	unset = [df for df in settings.meta.fields if df.default is not None and settings.get(df.fieldname) is None]
	for df in unset:
		settings.set(df.fieldname, df.default)
	changed = bool(unset)
	if not settings.lead_source:
		settings.lead_source = LEAD_SOURCE
		changed = True
	if changed:
		settings.save(ignore_permissions=True)


def form_script(doctype: str) -> str:
	return FORM_SCRIPT_SOURCE.read_text().replace("__CLASS__", doctype.replace(" ", "")).replace("__DOCTYPE__", doctype)


def ensure_form_scripts() -> None:
	for doctype, name in FORM_SCRIPTS.items():
		script = form_script(doctype)
		if frappe.db.exists(FORM_SCRIPT, name):
			doc = frappe.get_doc(FORM_SCRIPT, name)
			if doc.script == script and doc.dt == doctype and doc.view == "Form":
				continue
			doc.update({"dt": doctype, "view": "Form", "script": script})
			doc.save(ignore_permissions=True)
		else:
			frappe.get_doc(
				{"doctype": FORM_SCRIPT, "name": name, "dt": doctype, "view": "Form", "enabled": 1, "script": script}
			).insert(ignore_permissions=True)
