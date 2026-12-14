# SPDX-License-Identifier: AGPL-3.0-or-later
"""Meta Webhook Event: its title, from whatever arrived. Processing and retries are tested with the
conversation they write (test_meta_conversation)."""

from __future__ import annotations

import json
from datetime import datetime

import frappe
from frappe.tests import IntegrationTestCase

from meta_messaging import common, install
from meta_messaging.meta_messaging.doctype.meta_conversation import test_meta_conversation as base
from meta_messaging.meta_messaging.doctype.meta_webhook_event.meta_webhook_event import TITLE_CHARS, event_title
from meta_messaging.tests import schema

RECEIVED = datetime(2026, 12, 14, 9, 30, 5)


class TestMetaWebhookEvent(IntegrationTestCase):
	@classmethod
	def setUpClass(cls) -> None:
		super().setUpClass()
		install.ensure()

	def test_title_names_what_arrived_for_which_page_and_when(self) -> None:
		page_id = base.new_id()
		frappe.get_doc(
			{"doctype": common.CHANNEL, "page_id": page_id, "page_name": "Northwind Outdoor", "access_token": "t"}
		).insert(ignore_permissions=True)
		payload = json.dumps(
			{"object": "page", "entry": [{"id": page_id, "messaging": [{"message": {"mid": "m", "text": "hi"}}]}]}
		)
		self.assertEqual(
			event_title(payload, RECEIVED), "page/message · Northwind Outdoor (Messenger) · 2026-12-14 09:30:05"
		)
		stranger = base.new_id()
		self.assertIn(f" · {stranger} · ", event_title(payload.replace(page_id, stranger), RECEIVED))

	def test_title_of_an_unreadable_payload_and_its_length(self) -> None:
		self.assertEqual(event_title("not json", RECEIVED), "unreadable · no Page · 2026-12-14 09:30:05")
		self.assertEqual(event_title(None, RECEIVED), "unreadable · no Page · 2026-12-14 09:30:05")
		pages = [{"id": str(10**15 + n), "messaging": []} for n in range(30)]
		long = event_title(json.dumps({"object": "page", "entry": pages}), RECEIVED)
		self.assertEqual(len(long), TITLE_CHARS)

	def test_title_is_set_on_insert(self) -> None:
		event = frappe.get_doc({"doctype": common.WEBHOOK_EVENT, "payload": "42"}).insert(ignore_permissions=True)
		self.assertTrue(event.title.startswith("unreadable · no Page · "))


class TestMetaWebhookEventSchema(schema.SchemaCase):
	DOCTYPE = "Meta Webhook Event"
