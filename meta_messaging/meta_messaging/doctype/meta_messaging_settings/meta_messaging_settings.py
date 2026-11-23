# SPDX-License-Identifier: AGPL-3.0-or-later
import re

import frappe
from frappe import _
from frappe.model.document import Document

API_VERSION = re.compile(r"^v\d+\.\d+$")


class MetaMessagingSettings(Document):
	def validate(self):
		if not API_VERSION.match(self.api_version or ""):
			frappe.throw(_("Graph API Version looks like v27.0"))
