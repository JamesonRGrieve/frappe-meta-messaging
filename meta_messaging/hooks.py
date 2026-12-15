# SPDX-License-Identifier: AGPL-3.0-or-later
from . import __version__ as _version

app_name = "meta_messaging"
app_title = "Meta Messaging"
app_publisher = "Zephyrex Technologies Limited"
app_description = (
	"Messenger, Instagram and WhatsApp conversations in Frappe CRM: inbound messages on leads and deals, replies, "
	"read receipts, WhatsApp templates"
)
app_email = "jameson@zephyrex.ca"
app_license = "AGPL-3.0-or-later"
app_version = _version

required_apps = ["frappe", "crm"]

# Saving a doctype in developer mode rewrites its controller's typed field block.
export_python_type_annotations = True

# Communication's Messenger fields ship as fixtures in the app's module (App Map rule 6), so migrate converges them
# and uninstall removes them.
fixtures = [{"dt": "Custom Field", "filters": [["module", "=", "Meta Messaging"]]}]

# The lead source, the notification type and the CRM form scripts.
after_install = "meta_messaging.install.after_install"
after_migrate = ["meta_messaging.install.after_migrate"]
before_uninstall = "meta_messaging.install.before_uninstall"

scheduler_events = {
	# Events whose queued job was lost or failed get another go (up to inbound.MAX_ATTEMPTS).
	"cron": {"*/5 * * * *": ["meta_messaging.inbound.retry_pending"]},
	# WhatsApp channels' approved templates (whatsapp.py).
	"daily": ["meta_messaging.inbound.purge_events", "meta_messaging.whatsapp.sync_all_templates"],
}
