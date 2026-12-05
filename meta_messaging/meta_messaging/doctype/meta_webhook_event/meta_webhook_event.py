# SPDX-License-Identifier: AGPL-3.0-or-later
import frappe
from frappe.model.document import Document

from meta_messaging.inbound import retry_failed


class MetaWebhookEvent(Document):
	@frappe.whitelist()
	def retry(self) -> str:
		"""Form button: retry a Failed event. System Manager only."""
		frappe.only_for("System Manager")
		return retry_failed(self.name)
