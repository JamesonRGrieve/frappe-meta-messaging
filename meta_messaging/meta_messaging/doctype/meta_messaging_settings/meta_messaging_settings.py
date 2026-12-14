# SPDX-License-Identifier: AGPL-3.0-or-later
import re

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import get_url

API_VERSION = re.compile(r"^v\d+\.\d+$")
WEBHOOK_PATH = "/api/method/meta_messaging.webhook.receive"


class MetaMessagingSettings(Document):
	@property
	def webhook_url(self) -> str:
		"""This site's own callback URL for the Meta app (a virtual field: never stored, so it follows the
		site's host name)."""
		return get_url(WEBHOOK_PATH)

	@webhook_url.setter
	def webhook_url(self, _value) -> None:
		"""The desk posts the whole form back, this field included: what it sends is ignored."""

	def validate(self):
		if not API_VERSION.match(self.api_version or ""):
			frappe.throw(_("Graph API Version looks like v27.0"))
