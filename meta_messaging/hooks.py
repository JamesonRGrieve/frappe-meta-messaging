# SPDX-License-Identifier: AGPL-3.0-or-later
from . import __version__ as _version

app_name = "meta_messaging"
app_title = "Meta Messaging"
app_publisher = "Zephyrex Technologies Limited"
app_description = (
	"Messenger, Instagram and WhatsApp conversations in Frappe CRM: inbound messages on leads and deals, replies, "
	"read receipts, WhatsApp templates"
)
app_email = "info@zephyrex.ca"
app_license = "AGPL-3.0-or-later"
app_version: str = _version

# bench reads the assignment as text and needs `required_apps = [`, so the type is declared on its own line.
required_apps: list[str]
required_apps = ["frappe", "crm", "conversations"]

# Saving a doctype in developer mode rewrites its controller's typed field block.
export_python_type_annotations = True

# The Meta Channel doctype is a channel of the conversations inbox (Frappe Development Manager's design,
# 2026-12-15): conversations, leads, Communications, Inbound Events and the Messages button are the inbox's; this
# app receives Meta's webhooks and sends through the Graph API. One registration carries Messenger, Instagram and
# WhatsApp: the platform is each conversation's.
conversation_channels: list[dict[str, str]] = [
	{
		"doctype": "Meta Channel",
		"label": "Meta",
		"send": "meta_messaging.outbound.send",
		"reply_window": "meta_messaging.outbound.reply_window",
		"composer": "meta_messaging.outbound.composer",
		"process": "meta_messaging.inbound.process",
		"title": "meta_messaging.inbound.title",
	},
]

scheduler_events: dict[str, list[str]] = {
	# WhatsApp channels' approved templates (whatsapp.py).
	"daily": ["meta_messaging.whatsapp.sync_all_templates"],
}
