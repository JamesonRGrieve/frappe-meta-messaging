# SPDX-License-Identifier: AGPL-3.0-or-later
from typing import cast

import frappe
from frappe import _
from frappe.model.document import Document
from meta_messaging import whatsapp
from meta_messaging.common import (
	DEAL,
	ID_TAIL_CHARS,
	INSTAGRAM,
	LEAD,
	MESSENGER,
	UNNAMED_NUMBER,
	UNNAMED_PAGE,
	WHATSAPP,
)

# Data, not Link: these doctypes are crm_multi_company's, and a site without it must still install this app.
CRM_LINKS = {"business": "CRM Business", "lead_type": "CRM Lead Type"}


class MetaChannel(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF
		from meta_messaging.meta_messaging.doctype.meta_whatsapp_template.meta_whatsapp_template import (
			MetaWhatsAppTemplate,
		)

		access_token: DF.Password
		business: DF.Data | None
		enabled: DF.Check
		facebook_page: DF.Link | None
		instagram_account_id: DF.Data | None
		lead_owner: DF.Link | None
		lead_type: DF.Data | None
		page_id: DF.Data
		page_name: DF.Data | None
		platform: DF.Literal["Messenger", "WhatsApp"]
		title: DF.Data | None
		whatsapp_business_account_id: DF.Data | None
		whatsapp_templates: DF.Table[MetaWhatsAppTemplate]
	# end: auto-generated types

	def check_crm_links(self) -> None:
		for field, doctype in CRM_LINKS.items():
			value = self.get(field)
			if not value:
				continue
			if not frappe.db.exists("DocType", doctype):
				frappe.throw(
					_("{0} needs CRM Multi Company installed").format(_(cast("str", self.meta.get_label(field))))
				)
			if not frappe.db.exists(doctype, cast("str", value)):
				frappe.throw(_("{0} {1} not found").format(_(doctype), value))

	def check_whatsapp(self) -> None:
		"""A WhatsApp channel is a phone number in a WhatsApp Business Account: no Page, no Instagram account. Each
		template's Parameter Fields name one CRM Lead or Deal field per parameter."""
		if self.platform != WHATSAPP:
			if self.whatsapp_templates or self.whatsapp_business_account_id:
				frappe.throw(_("Only a WhatsApp channel has a WhatsApp Business Account and templates"))
			return
		if self.facebook_page or self.instagram_account_id:
			frappe.throw(_("A WhatsApp channel has no Facebook Page or Instagram account"))
		if not (self.whatsapp_business_account_id or "").isdigit():
			frappe.throw(_("WhatsApp Business Account ID must be the account's numeric ID"))
		lead, deal = frappe.get_meta(LEAD), frappe.get_meta(DEAL)
		for row in self.whatsapp_templates:
			fields = row.field_list()
			if not fields:
				continue
			if len(fields) != row.parameter_count:
				frappe.throw(
					_("Template {0} ({1}) takes {2} parameters; Parameter Fields names {3}").format(
						row.template_name, row.language, row.parameter_count, len(fields)
					)
				)
			unknown = [field for field in fields if not (lead.has_field(field) or deal.has_field(field))]
			if unknown:
				frappe.throw(
					_("Template {0}: {1} is not a CRM Lead or Deal field").format(row.template_name, ", ".join(unknown))
				)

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
				self.page_name = cast(
					"str | None", frappe.db.get_value("Facebook Page", self.facebook_page, "page_name")
				)
		if self.page_id and not self.page_id.isdigit():
			if self.platform == WHATSAPP:
				frappe.throw(_("Phone Number ID must be the number's numeric ID (not the phone number)"))
			frappe.throw(_("Page ID must be the Page's numeric ID"))
		if self.instagram_account_id and not self.instagram_account_id.isdigit():
			frappe.throw(_("Instagram Account ID must be the account's numeric ID"))
		# The list, the form and every link show this as the title, e.g. "Northwind Outdoor (Messenger)", or
		# "Northwind Outdoor (Messenger, Instagram)" with an Instagram account linked.
		# A document validated before insert has no platform yet: Messenger is the field's default.
		platform = self.platform or MESSENGER
		unnamed = UNNAMED_NUMBER if platform == WHATSAPP else UNNAMED_PAGE
		page = self.page_name or unnamed.format(self.page_id[-ID_TAIL_CHARS:])
		platforms = [_(platform)] + ([_(INSTAGRAM)] if self.instagram_account_id else [])
		self.title = f"{page} ({', '.join(platforms)})"
		self.check_whatsapp()
		self.check_crm_links()

	@frappe.whitelist()
	def sync_templates(self) -> int:
		"""Form button: sync the approved templates now. System Manager only. Returns how many there are."""
		frappe.only_for("System Manager")
		return whatsapp.sync_templates(str(self.name))
