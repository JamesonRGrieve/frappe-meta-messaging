# SPDX-License-Identifier: AGPL-3.0-or-later
"""Meta Messaging Settings: the Graph API version check and the site's own callback URL."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

import frappe
from frappe.tests import IntegrationTestCase
from meta_messaging import common
from meta_messaging.tests import schema

if TYPE_CHECKING:
	from meta_messaging.meta_messaging.doctype.meta_messaging_settings.meta_messaging_settings import (
		MetaMessagingSettings,
	)


class TestMetaMessagingSettings(IntegrationTestCase):
	def test_settings_refuse_a_malformed_api_version(self) -> None:
		settings = cast("MetaMessagingSettings", frappe.get_doc(common.SETTINGS))
		settings.api_version = "27"
		with self.assertRaisesRegex(frappe.ValidationError, "looks like v27.0"):
			settings.save(ignore_permissions=True)

	def test_settings_show_this_sites_callback_url_without_storing_it(self) -> None:
		expected = frappe.utils.get_url("/api/method/meta_messaging.webhook.receive")
		self.assertTrue(expected.startswith(("http://", "https://")))
		self.assertNotIn("<", expected)
		form = frappe.get_single(common.SETTINGS).as_dict()
		self.assertEqual(form["webhook_url"], expected)
		# The desk posts the whole form back, the virtual field included: the save keeps nothing of it.
		form["webhook_url"] = "https://stale.example.com/x"
		frappe.get_doc(form).save(ignore_permissions=True)
		self.assertFalse(frappe.db.exists("Singles", {"doctype": common.SETTINGS, "field": "webhook_url"}))
		settings = cast("MetaMessagingSettings", frappe.get_single(common.SETTINGS))
		settings.webhook_url = "https://stale.example.com/y"
		self.assertEqual(settings.webhook_url, expected)


class TestMetaMessagingSettingsSchema(schema.SchemaCase):
	DOCTYPE = "Meta Messaging Settings"
