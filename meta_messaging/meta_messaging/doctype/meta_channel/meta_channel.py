# SPDX-License-Identifier: AGPL-3.0-or-later
import frappe
from frappe import _
from frappe.model.document import Document


class MetaChannel(Document):
	def validate(self):
		# CRM's Facebook Page is named by its Page ID.
		if self.facebook_page:
			if not self.page_id:
				self.page_id = self.facebook_page
			elif self.page_id != self.facebook_page:
				frappe.throw(
					_("Page ID {0} doesn't match the CRM Facebook Page {1}").format(self.page_id, self.facebook_page)
				)
			if not self.page_name:
				self.page_name = frappe.db.get_value("Facebook Page", self.facebook_page, "page_name")
		if self.page_id and not self.page_id.isdigit():
			frappe.throw(_("Page ID must be the Page's numeric ID"))
		# The list and every link show this as the title: never leave it to the random name.
		if not self.page_name:
			self.page_name = self.page_id
