# SPDX-License-Identifier: AGPL-3.0-or-later
import frappe
from frappe import _
from frappe.model.document import Document
from meta_messaging.common import ID_TAIL_CHARS, INSTAGRAM, UNNAMED_PAGE

# Data, not Link: these doctypes are crm_multi_company's, and a site without it must still install this app.
CRM_LINKS = {"business": "CRM Business", "lead_type": "CRM Lead Type"}


class MetaChannel(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		access_token: DF.Password
		business: DF.Data | None
		enabled: DF.Check
		facebook_page: DF.Link | None
		instagram_account_id: DF.Data | None
		lead_owner: DF.Link | None
		lead_type: DF.Data | None
		page_id: DF.Data
		page_name: DF.Data | None
		platform: DF.Literal["Messenger"]
		title: DF.Data | None
	# end: auto-generated types

	def check_crm_links(self) -> None:
		for field, doctype in CRM_LINKS.items():
			value = self.get(field)
			if not value:
				continue
			if not frappe.db.exists("DocType", doctype):
				frappe.throw(_("{0} needs CRM Multi Company installed").format(_(self.meta.get_label(field))))
			if not frappe.db.exists(doctype, value):
				frappe.throw(_("{0} {1} not found").format(_(doctype), value))

	def validate(self) -> None:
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
		if self.instagram_account_id and not self.instagram_account_id.isdigit():
			frappe.throw(_("Instagram Account ID must be the account's numeric ID"))
		# The list, the form and every link show this as the title, e.g. "Northwind Outdoor (Messenger)", or
		# "Northwind Outdoor (Messenger, Instagram)" with an Instagram account linked.
		page = self.page_name or UNNAMED_PAGE.format(self.page_id[-ID_TAIL_CHARS:])
		platforms = [_(self.platform)] + ([_(INSTAGRAM)] if self.instagram_account_id else [])
		self.title = f"{page} ({', '.join(platforms)})"
		self.check_crm_links()
