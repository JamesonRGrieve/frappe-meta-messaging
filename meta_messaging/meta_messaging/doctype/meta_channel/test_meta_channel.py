# SPDX-License-Identifier: AGPL-3.0-or-later
"""Meta Channel: its Page from CRM's Facebook Page, its title, its token and its crm_multi_company fields."""

from __future__ import annotations

from typing import cast
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from meta_messaging import common, install
from meta_messaging.meta_messaging.doctype.meta_channel.meta_channel import MetaChannel
from meta_messaging.meta_messaging.doctype.meta_conversation import test_meta_conversation as base
from meta_messaging.tests import schema


class TestMetaChannel(IntegrationTestCase):
	@classmethod
	def setUpClass(cls) -> None:
		super().setUpClass()
		install.ensure()

	def new_channel(self, **fields: object) -> MetaChannel:
		return cast(MetaChannel, frappe.get_doc({"doctype": common.CHANNEL, **fields}))

	def make_channel(self, **fields: object) -> MetaChannel:
		doc = frappe.get_doc(
			{"doctype": common.CHANNEL, "page_id": base.new_id(), "access_token": base.PAGE_TOKEN, **fields}
		)
		return cast(MetaChannel, doc.insert(ignore_permissions=True))

	def test_title_is_the_page_name_or_the_page_ids_tail(self) -> None:
		named = self.make_channel(page_name="Northwind Outdoor")
		self.assertEqual(named.title, "Northwind Outdoor (Messenger)")
		unnamed = self.make_channel()
		self.assertEqual(unnamed.title, f"Page {unnamed.page_id[-4:]} (Messenger)")
		self.assertFalse(unnamed.page_name)

	def test_instagram_account_shows_in_the_title_and_must_be_numeric(self) -> None:
		channel = self.make_channel(page_name="Northwind Outdoor", instagram_account_id=base.new_id())
		self.assertEqual(channel.title, "Northwind Outdoor (Messenger, Instagram)")
		channel.instagram_account_id = "northwind.outdoor"
		with self.assertRaisesRegex(frappe.ValidationError, "account's numeric ID"):
			channel.validate()

	def test_channel_without_a_token_is_refused(self) -> None:
		channel = self.make_channel()
		frappe.db.set_value(common.CHANNEL, channel.name, "access_token", None)
		frappe.db.delete("__Auth", {"doctype": common.CHANNEL, "name": channel.name})
		with self.assertRaisesRegex(frappe.ValidationError, "has no access token"):
			common.channel_token(str(channel.name))

	def test_channel_takes_its_page_from_crm_facebook_page(self) -> None:
		page_id = base.new_id()
		frappe.get_doc({"doctype": "Facebook Page", "id": page_id, "page_name": "CRM's Page"}).insert(
			ignore_permissions=True
		)
		channel = self.new_channel(facebook_page=page_id, access_token=base.PAGE_TOKEN)
		channel.insert(ignore_permissions=True)
		self.assertEqual((channel.page_id, channel.page_name), (page_id, "CRM's Page"))
		named = self.new_channel(facebook_page=page_id, page_id=page_id, page_name="Ours")
		# Validated before insert, so its platform is still None: the title takes Messenger, the default.
		self.assertIsNone(named.platform)
		named.validate()
		self.assertEqual((named.page_name, named.title), ("Ours", "Ours (Messenger)"))
		mismatched = self.new_channel(facebook_page=page_id, page_id=base.new_id())
		with self.assertRaisesRegex(frappe.ValidationError, "doesn't match the CRM Facebook Page"):
			mismatched.validate()
		with self.assertRaisesRegex(frappe.ValidationError, "numeric ID"):
			self.new_channel(page_id="my-page").validate()

	def test_channel_business_and_lead_type_need_crm_multi_company(self) -> None:
		channel = self.make_channel()
		channel.business = "Zephyrex"
		with self.assertRaisesRegex(frappe.ValidationError, "needs CRM Multi Company"):
			channel.save(ignore_permissions=True)
		channel.reload()
		channel.lead_type = "Sales Prospect"
		installed = {"DocType": True, "CRM Lead Type": False}

		def exists(doctype: str, _name: object = None) -> bool:
			return installed[doctype]

		with patch.object(frappe.db, "exists", side_effect=exists):
			with self.assertRaisesRegex(frappe.ValidationError, "not found"):
				channel.check_crm_links()
			installed["CRM Lead Type"] = True
			channel.check_crm_links()


class TestMetaChannelSchema(schema.SchemaCase):
	DOCTYPE = "Meta Channel"
