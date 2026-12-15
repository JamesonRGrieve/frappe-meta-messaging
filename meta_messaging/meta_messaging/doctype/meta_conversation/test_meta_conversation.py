# SPDX-License-Identifier: AGPL-3.0-or-later
"""Integration tests on a real site (``bench --site <site> run-tests --app meta_messaging``): the
webhook's signature gate, inbound messages to leads and Communications, redelivery and echoes, read
receipts, attachments, replies and the 24-hour window, relinking, and access.

Meta's Graph API is replaced by a recording transport that answers with the documented response shapes
(``tests/test_graph.py`` checks the request shapes); every other part is the real CRM on a real DB."""

from __future__ import annotations

import base64
import json
import secrets
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any, cast
from unittest.mock import patch
from zoneinfo import ZoneInfo

from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request
from werkzeug.wrappers import Response as WerkzeugResponse

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import get_system_timezone, now_datetime
from meta_messaging import common, inbound, install, outbound, webhook
from meta_messaging.graph import Download, GraphClient, Response
from meta_messaging.meta_messaging.doctype.meta_conversation import meta_conversation
from meta_messaging.meta_messaging.doctype.meta_conversation.meta_conversation import MetaConversation
from meta_messaging.signature import expected_signature
from meta_messaging.tests import schema

APP_SECRET = "test-app-secret"
VERIFY_TOKEN = "test-verify-token"
PAGE_TOKEN = "test-page-token"
SALES_USER = "meta-sales@example.com"
# A Sales User who neither owns nor is assigned any lead the tests make, so CRM gives them no access to them.
LIMITED_USER = "meta-limited@example.com"
# A 2x2 JPEG made with Pillow.
TINY_JPEG = (
	"/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgy"
	"PC4zNDL/2wBDAQkJCQwLDBgNDRgyIRwhMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjL/wAARCAACAAID"
	"ASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKB"
	"kaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZ"
	"mqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQF"
	"BgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5"
	"OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX"
	"2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwDkKKKK8U/TD//Z"
)


class Graph:
	"""Answers Graph calls in order and records them. A call nobody queued an answer for fails the test."""

	def __init__(self) -> None:
		self.answers: list[Response] = []
		self.calls: list[tuple[str, str, dict[str, str], Mapping[str, Any] | None]] = []
		self.files: dict[str, Download] = {}
		self.download_headers: list[dict[str, str]] = []

	def transport(
		self, method: str, url: str, params: Mapping[str, str], body: Mapping[str, Any] | None, timeout: float
	) -> Response:
		self.calls.append((method, url, dict(params), body))
		if not self.answers:
			raise AssertionError(f"unexpected Graph call {method} {url}")
		return self.answers.pop(0)

	def downloader(self, url: str, max_bytes: int, timeout: float, headers: Mapping[str, str]) -> Download:
		self.download_headers.append(dict(headers))
		return self.files[url]


def new_id() -> str:
	return str(secrets.randbelow(10**15) + 10**15)


def make_sales_user(email: str, first_name: str) -> None:
	"""A Sales User, unless the site already has the user."""
	frappe.get_doc(
		{
			"doctype": "User",
			"email": email,
			"first_name": first_name,
			"send_welcome_email": 0,
			"roles": [{"role": "Sales User"}],
		}
	).insert(ignore_permissions=True, ignore_if_duplicate=True)


def ms(at: datetime) -> int:
	"""A naive system-timezone datetime (what Frappe stores) as Meta's epoch milliseconds."""
	return int(at.replace(tzinfo=ZoneInfo(get_system_timezone())).timestamp() * 1000)


class TestMetaMessaging(IntegrationTestCase):
	@classmethod
	def setUpClass(cls) -> None:
		super().setUpClass()
		install.ensure()
		settings = frappe.get_single(common.SETTINGS)
		settings.update(
			{
				"enabled": 1,
				"app_secret": APP_SECRET,
				"verify_token": VERIFY_TOKEN,
				"create_leads": 1,
				"fetch_profiles": 1,
				"download_attachments": 1,
				"max_attachment_mb": 1,
			}
		)
		settings.save(ignore_permissions=True)
		for email, first_name in ((SALES_USER, "Meta Sales"), (LIMITED_USER, "Meta Limited")):
			make_sales_user(email, first_name)
		cls.admin_address = frappe.db.get_value("User", "Administrator", "email")

	def setUp(self) -> None:
		self.graph = Graph()
		common.set_graph_client(GraphClient(transport=self.graph.transport, downloader=self.graph.downloader))
		frappe.clear_cache(doctype=common.SETTINGS)
		self.page_id = new_id()
		self.channel = frappe.get_doc(
			{
				"doctype": common.CHANNEL,
				"page_id": self.page_id,
				"page_name": "Test Page",
				"access_token": PAGE_TOKEN,
				"lead_owner": "Administrator",
			}
		).insert(ignore_permissions=True)
		self.psid = new_id()

	def tearDown(self) -> None:
		common.set_graph_client(None)
		frappe.set_user("Administrator")

	# ------------------------------------------------------------ helpers

	def payload(self, *events: dict[str, Any]) -> dict[str, Any]:
		return {
			"object": "page",
			"entry": [{"id": self.page_id, "time": ms(now_datetime()), "messaging": list(events)}],
		}

	def text_event(
		self, text: str | None, mid: str | None = None, at: datetime | None = None, psid: str | None = None
	) -> dict[str, Any]:
		return {
			"sender": {"id": psid or self.psid},
			"recipient": {"id": self.page_id},
			"timestamp": ms(at or now_datetime()),
			"message": {"mid": mid or f"m_{new_id()}", "text": text},
		}

	def deliver(self, payload: dict[str, Any]) -> str:
		event = frappe.get_doc({"doctype": common.WEBHOOK_EVENT, "payload": json.dumps(payload)}).insert(
			ignore_permissions=True
		)
		inbound.process_event(event.name)
		return event.name

	def profile(self, first: str = "Ada", last: str = "Lovelace") -> None:
		self.graph.answers.append(Response(200, {"first_name": first, "last_name": last, "id": self.psid}))

	def conversation(self, psid: str | None = None) -> MetaConversation | None:
		name = frappe.db.get_value(
			common.CONVERSATION, {"channel": self.channel.name, "participant_id": psid or self.psid}
		)
		return cast(MetaConversation, frappe.get_doc(common.CONVERSATION, name)) if name else None

	def messages(self, conversation: str) -> list[dict[str, Any]]:
		return frappe.get_all(
			common.COMMUNICATION,
			filters={"meta_conversation": conversation},
			fields=[
				"name",
				"sent_or_received",
				"content",
				"reference_doctype",
				"reference_name",
				"sender",
				"delivery_status",
				"read_by_recipient",
				"communication_medium",
				"meta_message_id",
			],
			order_by="communication_date asc",
		)

	def call_webhook(
		self,
		method: str,
		body: bytes = b"",
		headers: dict[str, str] | None = None,
		query: dict[str, str] | None = None,
	) -> WerkzeugResponse:
		frappe.local.request = Request(
			EnvironBuilder(
				method=method, data=body, headers=headers or {}, query_string=query, content_type="application/json"
			).get_environ()
		)
		try:
			return webhook.receive()
		finally:
			frappe.local.request = None

	# ------------------------------------------------------------ install

	def test_install_is_idempotent_and_adds_form_scripts(self) -> None:
		install.ensure()
		install.ensure()
		for doctype, name in install.FORM_SCRIPTS.items():
			script = frappe.get_doc("CRM Form Script", name)
			self.assertEqual(script.dt, doctype)
			self.assertIn(f"class {doctype.replace(' ', '')} {{", script.script)
			self.assertNotIn("__CLASS__", script.script)
		self.assertTrue(frappe.db.exists("CRM Lead Source", common.LEAD_SOURCE))
		self.assertIn(common.NOTIFICATION_TYPE, frappe.get_meta("CRM Notification").get_options("type"))
		for fieldname in ("meta_message_id", "meta_conversation"):
			self.assertEqual(
				frappe.db.get_value("Custom Field", {"dt": common.COMMUNICATION, "fieldname": fieldname}, "module"),
				install.MODULE,
			)
		self.assertEqual(
			frappe.db.get_value(
				"Property Setter",
				{"doc_type": "CRM Notification", "field_name": "type", "property": "options"},
				"module",
			),
			install.MODULE,
		)

	def test_uninstall_takes_the_form_scripts_and_a_migrate_restores_them(self) -> None:
		install.before_uninstall()
		install.before_uninstall()  # already gone: no error
		for name in install.FORM_SCRIPTS.values():
			self.assertFalse(frappe.db.exists("CRM Form Script", name))
		install.after_migrate()
		for name in install.FORM_SCRIPTS.values():
			self.assertTrue(frappe.db.exists("CRM Form Script", name))
		# A hand edit is overwritten by the next migrate: the app owns these scripts.
		lead_script = install.FORM_SCRIPTS[common.LEAD]
		frappe.db.set_value("CRM Form Script", lead_script, "script", "// edited")
		install.after_install()
		self.assertEqual(
			frappe.db.get_value("CRM Form Script", lead_script, "script"), install.form_script(common.LEAD)
		)

	# ------------------------------------------------------------ webhook

	def test_handshake_echoes_challenge_only_for_the_verify_token(self) -> None:
		ok = self.call_webhook(
			"GET", query={"hub.mode": "subscribe", "hub.verify_token": VERIFY_TOKEN, "hub.challenge": "8675309"}
		)
		self.assertEqual((ok.status_code, ok.get_data(as_text=True)), (200, "8675309"))
		bad = self.call_webhook(
			"GET", query={"hub.mode": "subscribe", "hub.verify_token": "guess", "hub.challenge": "1"}
		)
		self.assertEqual(bad.status_code, 403)

	def test_forged_event_refused_and_not_stored(self) -> None:
		body = json.dumps(self.payload(self.text_event("forged"))).encode()
		before = frappe.db.count(common.WEBHOOK_EVENT)
		for header in (None, "sha256=" + "0" * 64, expected_signature("wrong-secret", body)):
			response = self.call_webhook("POST", body, {webhook.SIGNATURE_HEADER: header} if header else {})
			self.assertEqual(response.status_code, 403)
		self.assertEqual(frappe.db.count(common.WEBHOOK_EVENT), before)

	def test_signed_event_stored_raw_and_acknowledged(self) -> None:
		body = json.dumps(self.payload(self.text_event("café")), ensure_ascii=True).encode()
		response = self.call_webhook("POST", body, {webhook.SIGNATURE_HEADER: expected_signature(APP_SECRET, body)})
		self.assertEqual((response.status_code, response.get_data(as_text=True)), (200, webhook.ACK_BODY))
		stored = frappe.get_last_doc(common.WEBHOOK_EVENT)
		self.assertEqual((stored.payload, stored.status), (body.decode(), "Pending"))

	# ------------------------------------------------------------ inbound

	def test_first_message_creates_conversation_lead_and_received_chat(self) -> None:
		self.profile()
		mid = f"m_{new_id()}"
		self.deliver(self.payload(self.text_event("Do you <b>ship</b> to Edmonton?", mid=mid)))

		conversation = self.conversation()
		self.assertEqual(conversation.participant_name, "Ada Lovelace")
		self.assertEqual(conversation.reference_doctype, "CRM Lead")
		self.assertTrue(conversation.unread)
		self.assertIsNotNone(conversation.last_inbound_at)
		lead = frappe.get_doc("CRM Lead", conversation.reference_name)
		self.assertEqual((lead.first_name, lead.last_name, lead.source), ("Ada", "Lovelace", common.LEAD_SOURCE))
		(message,) = self.messages(conversation.name)
		self.assertEqual(
			(message.sent_or_received, message.communication_medium, message.meta_message_id), ("Received", "Chat", mid)
		)
		self.assertEqual((message.reference_doctype, message.reference_name), ("CRM Lead", lead.name))
		self.assertIn("&lt;b&gt;ship&lt;/b&gt;", message.content)
		# The profile was asked for with the Page token.
		self.assertEqual(self.graph.calls[0][2]["access_token"], PAGE_TOKEN)

	def test_message_shows_in_crm_lead_activity(self) -> None:
		from crm.api.activities import get_activities

		self.profile()
		self.deliver(self.payload(self.text_event("timeline check")))
		lead = self.conversation().reference_name
		activities = get_activities(lead)[0]
		self.assertTrue(
			any(
				a.get("activity_type") == "communication" and "timeline check" in (a["data"]["content"] or "")
				for a in activities
			)
		)

	def test_redelivery_never_duplicates(self) -> None:
		self.profile()
		event = self.text_event("once", mid=f"m_{new_id()}")
		self.deliver(self.payload(event))
		self.deliver(self.payload(event))
		self.assertEqual(len(self.messages(self.conversation().name)), 1)

	def test_unnamed_when_meta_withholds_the_profile(self) -> None:
		self.graph.answers.append(
			Response(400, {"error": {"message": "(#230) Requires pages_messaging permission", "code": 230}})
		)
		self.deliver(self.payload(self.text_event("hi")))
		conversation = self.conversation()
		self.assertEqual(conversation.participant_name, f"Messenger contact {self.psid[-4:]}")
		lead = frappe.get_doc(common.LEAD, conversation.reference_name)
		self.assertEqual((lead.first_name, lead.last_name), ("Messenger", f"contact {self.psid[-4:]}"))
		self.assertTrue(conversation.reference_name)

	def test_no_lead_when_create_leads_off(self) -> None:
		frappe.db.set_single_value(common.SETTINGS, "create_leads", 0)
		frappe.clear_cache(doctype=common.SETTINGS)
		try:
			self.profile()
			self.deliver(self.payload(self.text_event("hold me")))
			conversation = self.conversation()
			self.assertFalse(conversation.reference_name)
			self.assertEqual(len(self.messages(conversation.name)), 1)
		finally:
			frappe.db.set_single_value(common.SETTINGS, "create_leads", 1)
			frappe.clear_cache(doctype=common.SETTINGS)

	def test_echo_from_meta_inbox_recorded_as_sent(self) -> None:
		self.profile()
		self.deliver(self.payload(self.text_event("question")))
		echo = {
			"sender": {"id": self.page_id},
			"recipient": {"id": self.psid},
			"timestamp": ms(now_datetime()),
			"message": {
				"is_echo": True,
				"app_id": 26390203743090,
				"mid": f"m_{new_id()}",
				"text": "answered in Meta's inbox",
			},
		}
		self.deliver(self.payload(echo))
		received, sent = self.messages(self.conversation().name)
		self.assertEqual((received.sent_or_received, sent.sent_or_received), ("Received", "Sent"))
		self.assertIn("answered in Meta", sent.content)

	def image_event(self, url: str) -> dict[str, Any]:
		event = self.text_event(None)
		event["message"] = {"mid": f"m_{new_id()}", "attachments": [{"type": "image", "payload": {"url": url}}]}
		return event

	def assert_processed(self, event_name: str) -> None:
		status, error = frappe.db.get_value(common.WEBHOOK_EVENT, event_name, ["status", "error"])
		self.assertEqual(status, "Processed", error)

	def test_attachment_copied_to_a_private_file(self) -> None:
		self.profile()
		url = "https://scontent.example/photo.jpg"
		# A real JPEG: Frappe strips EXIF from uploaded JPEGs through PIL.
		self.graph.files[url] = Download(base64.b64decode(TINY_JPEG), "image/jpeg")
		self.assert_processed(self.deliver(self.payload(self.image_event(url))))
		(message,) = self.messages(self.conversation().name)
		(file,) = frappe.get_all(
			"File",
			filters={"attached_to_doctype": "Communication", "attached_to_name": message.name},
			fields=["file_url", "is_private"],
		)
		self.assertTrue(file.is_private)
		self.assertIn(file.file_url, message.content)

	def test_unreadable_image_keeps_the_message_as_a_label(self) -> None:
		self.profile()
		url = "https://scontent.example/broken.jpg"
		self.graph.files[url] = Download(b"\xff\xd8\xff not a jpeg", "image/jpeg")
		self.assert_processed(self.deliver(self.payload(self.image_event(url))))
		(message,) = self.messages(self.conversation().name)
		self.assertFalse(
			frappe.get_all("File", filters={"attached_to_doctype": "Communication", "attached_to_name": message.name})
		)
		self.assertIn("<p>[Image]</p>", message.content)

	def test_unknown_page_fails_the_event_at_once(self) -> None:
		payload = self.payload(self.text_event("lost"))
		payload["entry"][0]["id"] = new_id()
		name = self.deliver(payload)
		event = frappe.get_doc(common.WEBHOOK_EVENT, name)
		self.assertEqual((event.status, event.attempts), ("Failed", 1))
		self.assertIn("No enabled Meta Channel", event.error)

	def test_event_failing_part_way_writes_nothing(self) -> None:
		"""The first entry's message is written before the second entry's unknown Page fails the event:
		the savepoint takes the message, its conversation and its lead back out."""
		self.profile()
		good = self.text_event("first, fine", at=now_datetime() - timedelta(seconds=5))
		payload = self.payload(good)
		payload["entry"].append({"id": new_id(), "messaging": [self.text_event("second", psid=new_id())]})
		leads_before = frappe.db.count("CRM Lead")
		name = self.deliver(payload)
		self.assertEqual(frappe.db.get_value(common.WEBHOOK_EVENT, name, "status"), "Failed")
		self.assertFalse(frappe.db.exists(common.COMMUNICATION, {"meta_message_id": good["message"]["mid"]}))
		self.assertIsNone(self.conversation())
		self.assertEqual(frappe.db.count("CRM Lead"), leads_before)

	def test_retryable_failure_stays_pending_and_counts_attempts(self) -> None:
		self.profile()
		frappe.db.set_value(common.CHANNEL, self.channel.name, "enabled", 0)
		name = self.deliver(self.payload(self.text_event("while disabled")))
		self.assertEqual(frappe.db.get_value(common.WEBHOOK_EVENT, name, "status"), "Failed")
		frappe.db.set_value(common.CHANNEL, self.channel.name, "enabled", 1)
		frappe.db.set_value(common.WEBHOOK_EVENT, name, {"status": "Pending", "attempts": inbound.MAX_ATTEMPTS - 2})
		bad = {
			"object": "page",
			"entry": [
				{
					"id": self.page_id,
					"messaging": [{"sender": {"id": self.psid}, "timestamp": 1, "message": {"text": "no mid"}}],
				}
			],
		}
		frappe.db.set_value(common.WEBHOOK_EVENT, name, "payload", json.dumps(bad))
		inbound.process_event(name)
		self.assertEqual(
			frappe.db.get_value(common.WEBHOOK_EVENT, name, ["status", "attempts"]),
			("Pending", inbound.MAX_ATTEMPTS - 1),
		)
		inbound.process_event(name)
		self.assertEqual(
			frappe.db.get_value(common.WEBHOOK_EVENT, name, ["status", "attempts"]), ("Failed", inbound.MAX_ATTEMPTS)
		)

	def test_failed_event_retried_by_hand_once_its_cause_is_fixed(self) -> None:
		frappe.db.set_value(common.CHANNEL, self.channel.name, "enabled", 0)
		event = self.text_event("sent while disabled")
		name = self.deliver(self.payload(event))
		doc = frappe.get_doc(common.WEBHOOK_EVENT, name)
		frappe.set_user(SALES_USER)
		with self.assertRaises(frappe.PermissionError):
			doc.retry()
		frappe.set_user("Administrator")
		frappe.db.set_value(common.CHANNEL, self.channel.name, "enabled", 1)
		self.profile()
		self.assertEqual(doc.retry(), "Processed")
		self.assertEqual(frappe.db.get_value(common.WEBHOOK_EVENT, name, "attempts"), 1)
		self.assertTrue(frappe.db.exists(common.COMMUNICATION, {"meta_message_id": event["message"]["mid"]}))
		with self.assertRaisesRegex(frappe.ValidationError, "Only a Failed event"):
			doc.retry()

	def test_owner_notified_of_a_new_message(self) -> None:
		frappe.db.set_value(common.CHANNEL, self.channel.name, "lead_owner", SALES_USER)
		self.profile()
		self.deliver(self.payload(self.text_event("ping the owner")))
		conversation = self.conversation()
		notification = frappe.get_all(
			"CRM Notification",
			filters={
				"to_user": SALES_USER,
				"type": common.NOTIFICATION_TYPE,
				"notification_type_doc": conversation.name,
			},
			fields=["reference_doctype", "reference_name", "message"],
		)
		self.assertEqual(len(notification), 1)
		self.assertEqual(
			(notification[0].reference_doctype, notification[0].reference_name),
			("CRM Lead", conversation.reference_name),
		)
		self.assertIn("ping the owner", notification[0].message)

	# ------------------------------------------------------------ outbound

	def start_conversation(self, minutes_ago: int = 5) -> MetaConversation | None:
		self.profile()
		self.deliver(self.payload(self.text_event("hello?", at=now_datetime() - timedelta(minutes=minutes_ago))))
		return self.conversation()

	def test_reply_inside_window_is_sent_and_recorded(self) -> None:
		conversation = self.start_conversation()
		self.graph.answers.append(Response(200, {"recipient_id": self.psid, "message_id": "m_reply_1"}))
		outbound.send_message(conversation.name, "  Yes, we do.  ")
		method, url, params, body = self.graph.calls[-1]
		self.assertEqual((method, url), ("POST", f"https://graph.facebook.com/v27.0/{self.page_id}/messages"))
		self.assertEqual(
			body, {"recipient": {"id": self.psid}, "messaging_type": "RESPONSE", "message": {"text": "Yes, we do."}}
		)
		sent = self.messages(conversation.name)[-1]
		self.assertEqual(
			(sent.sent_or_received, sent.meta_message_id, sent.sender, sent.delivery_status),
			("Sent", "m_reply_1", self.admin_address, "Sent"),
		)

		# Its echo arrives later and adds nothing.
		echo = {
			"sender": {"id": self.page_id},
			"recipient": {"id": self.psid},
			"timestamp": ms(now_datetime()),
			"message": {"is_echo": True, "mid": "m_reply_1", "text": "Yes, we do."},
		}
		self.deliver(self.payload(echo))
		self.assertEqual(len(self.messages(conversation.name)), 2)

	def test_reply_claims_an_echo_that_landed_first(self) -> None:
		conversation = self.start_conversation()
		echo = {
			"sender": {"id": self.page_id},
			"recipient": {"id": self.psid},
			"timestamp": ms(now_datetime()),
			"message": {"is_echo": True, "mid": "m_race", "text": "race"},
		}
		self.deliver(self.payload(echo))
		self.graph.answers.append(Response(200, {"recipient_id": self.psid, "message_id": "m_race"}))
		outbound.send_message(conversation.name, "race")
		sent = [m for m in self.messages(conversation.name) if m.meta_message_id == "m_race"]
		self.assertEqual(len(sent), 1)
		self.assertEqual(sent[0].sender, self.admin_address)

	def test_reply_refused_after_24_hours_without_calling_meta(self) -> None:
		conversation = self.start_conversation(minutes_ago=24 * 60 + 1)
		with self.assertRaisesRegex(frappe.ValidationError, "24-hour reply window"):
			outbound.send_message(conversation.name, "too late")
		self.assertEqual([c for c in self.graph.calls if c[0] == "POST"], [])

	def human_agent_replies(self, on: int) -> None:
		settings = frappe.get_single(common.SETTINGS)
		settings.set("human_agent_replies", on)
		settings.save(ignore_permissions=True)

	def started(self, minutes_ago: int = 5) -> MetaConversation:
		conversation = self.start_conversation(minutes_ago)
		assert conversation is not None
		return conversation

	def last_body(self) -> Mapping[str, Any]:
		body = self.graph.calls[-1][3]
		assert body is not None
		return body

	def test_human_agent_reply_after_24_hours_is_tagged(self) -> None:
		conversation = self.started(minutes_ago=3 * 24 * 60)
		self.human_agent_replies(1)
		self.addCleanup(self.human_agent_replies, 0)
		(thread,) = outbound.get_threads("CRM Lead", str(conversation.reference_name))
		self.assertTrue(thread["can_reply"])
		self.graph.answers.append(Response(200, {"recipient_id": self.psid, "message_id": "m_human"}))
		outbound.send_message(str(conversation.name), "Sorry for the wait")
		self.assertEqual(
			self.last_body(),
			{
				"recipient": {"id": self.psid},
				"messaging_type": "MESSAGE_TAG",
				"message": {"text": "Sorry for the wait"},
				"tag": "HUMAN_AGENT",
			},
		)
		self.assertEqual(self.messages(str(conversation.name))[-1]["meta_message_id"], "m_human")

	def test_human_agent_reply_inside_24_hours_is_a_standard_one(self) -> None:
		conversation = self.started()
		self.human_agent_replies(1)
		self.addCleanup(self.human_agent_replies, 0)
		self.graph.answers.append(Response(200, {"recipient_id": self.psid, "message_id": "m_standard"}))
		outbound.send_message(str(conversation.name), "Quick one")
		body = self.last_body()
		self.assertEqual(body["messaging_type"], "RESPONSE")
		self.assertNotIn("tag", body)

	def test_human_agent_reply_refused_after_7_days_without_calling_meta(self) -> None:
		conversation = self.started(minutes_ago=7 * 24 * 60 + 1)
		self.human_agent_replies(1)
		self.addCleanup(self.human_agent_replies, 0)
		(thread,) = outbound.get_threads("CRM Lead", str(conversation.reference_name))
		self.assertFalse(thread["can_reply"])
		self.assertIn("7-day human agent reply window is closed", thread["html"])
		with self.assertRaisesRegex(frappe.ValidationError, "7-day human agent reply window"):
			outbound.send_message(str(conversation.name), "far too late")
		self.assertEqual([c for c in self.graph.calls if c[0] == "POST"], [])

	def test_meta_refusal_surfaces_and_records_nothing(self) -> None:
		conversation = self.start_conversation()
		self.graph.answers.append(
			Response(400, {"error": {"message": "(#551) This person isn't available right now.", "code": 551}})
		)
		with self.assertRaisesRegex(frappe.ValidationError, "isn't available"):
			outbound.send_message(conversation.name, "hello")
		self.assertEqual(len(self.messages(conversation.name)), 1)

	def test_read_receipt_marks_sent_messages_read(self) -> None:
		conversation = self.start_conversation()
		self.graph.answers.append(Response(200, {"recipient_id": self.psid, "message_id": "m_to_read"}))
		outbound.send_message(conversation.name, "read me")
		read = {
			"sender": {"id": self.psid},
			"recipient": {"id": self.page_id},
			"timestamp": ms(now_datetime()) + 1000,
			"read": {"watermark": ms(now_datetime()) + 1000},
		}
		self.deliver(self.payload(read))
		sent = self.messages(conversation.name)[-1]
		self.assertEqual((sent.read_by_recipient, sent.delivery_status), (1, "Read"))

	def test_threads_render_mark_read_and_report_window(self) -> None:
		conversation = self.start_conversation()
		(thread,) = outbound.get_threads("CRM Lead", conversation.reference_name)
		self.assertTrue(thread["can_reply"])
		self.assertIn("hello?", thread["html"])
		self.assertFalse(frappe.db.get_value(common.CONVERSATION, conversation.name, "unread"))
		self.assertTrue(outbound.has_conversations("CRM Lead", conversation.reference_name))

	def test_deal_sees_its_leads_conversation_and_relinking_moves_messages(self) -> None:
		conversation = self.start_conversation()
		deal = frappe.get_doc(
			{"doctype": "CRM Deal", "lead": conversation.reference_name, "organization_name": "Meta Test Org"}
		)
		deal.insert(ignore_permissions=True)
		self.assertEqual(len(outbound.get_threads("CRM Deal", deal.name)), 1)

		conversation.reference_doctype = "CRM Deal"
		conversation.reference_name = deal.name
		conversation.save()
		(message,) = self.messages(conversation.name)
		self.assertEqual((message.reference_doctype, message.reference_name), ("CRM Deal", deal.name))

	def test_only_sales_roles_with_access_reach_threads(self) -> None:
		conversation = self.start_conversation()
		frappe.set_user("Guest")
		with self.assertRaises(frappe.PermissionError):
			outbound.get_threads("CRM Lead", conversation.reference_name)
		with self.assertRaises(frappe.PermissionError):
			outbound.send_message(conversation.name, "hi")
		frappe.set_user("Administrator")
		with self.assertRaises(frappe.ValidationError):
			outbound.get_threads("ToDo", "anything")

	def test_sales_user_without_access_to_the_lead_is_refused(self) -> None:
		conversation = self.start_conversation()
		frappe.set_user(LIMITED_USER)
		with self.assertRaises(frappe.PermissionError):
			outbound.has_conversations("CRM Lead", conversation.reference_name)
		with self.assertRaises(frappe.PermissionError):
			outbound.send_message(conversation.name, "not mine")
		# Relinking a conversation to a lead the user can't write is refused by the conversation itself.
		mine = frappe.get_doc(common.CONVERSATION, conversation.name)
		mine.reference_name = conversation.reference_name
		with self.assertRaisesRegex(frappe.PermissionError, "Not permitted to link"):
			mine.validate()

	def test_send_refusals_before_meta_is_called(self) -> None:
		conversation = self.start_conversation()
		with self.assertRaisesRegex(frappe.ValidationError, "Write a message first"):
			outbound.send_message(conversation.name, "   ")
		frappe.db.set_single_value(common.SETTINGS, "enabled", 0)
		frappe.clear_cache(doctype=common.SETTINGS)
		try:
			with self.assertRaisesRegex(frappe.ValidationError, "turned off"):
				outbound.send_message(conversation.name, "hello")
		finally:
			frappe.db.set_single_value(common.SETTINGS, "enabled", 1)
			frappe.clear_cache(doctype=common.SETTINGS)
		frappe.db.set_single_value(common.SETTINGS, "create_leads", 0)
		frappe.clear_cache(doctype=common.SETTINGS)
		try:
			self.profile()
			self.deliver(self.payload(self.text_event("unlinked", psid=new_id())))
		finally:
			frappe.db.set_single_value(common.SETTINGS, "create_leads", 1)
			frappe.clear_cache(doctype=common.SETTINGS)
		unlinked = frappe.get_last_doc(common.CONVERSATION, filters={"channel": self.channel.name})
		self.assertFalse(unlinked.reference_name)
		with self.assertRaisesRegex(frappe.ValidationError, "Link this conversation"):
			outbound.send_message(unlinked.name, "hello")
		self.assertEqual([c for c in self.graph.calls if c[0] == "POST"], [])

	def test_reply_wins_a_race_with_its_echo_at_insert(self) -> None:
		"""The echo commits between the reply's lookup and its insert: the unique id turns the insert into
		an update of the echo."""
		conversation = self.start_conversation()
		echo = {
			"sender": {"id": self.page_id},
			"recipient": {"id": self.psid},
			"timestamp": ms(now_datetime()),
			"message": {"is_echo": True, "mid": "m_late_race", "text": "race"},
		}
		self.deliver(self.payload(echo))
		self.graph.answers.append(Response(200, {"recipient_id": self.psid, "message_id": "m_late_race"}))
		with patch.object(outbound, "recorded", return_value=None):
			outbound.send_message(conversation.name, "race")
		sent = [m for m in self.messages(conversation.name) if m.meta_message_id == "m_late_race"]
		self.assertEqual([m.sender for m in sent], [self.admin_address])

	def test_deal_without_a_lead_and_threads_already_read(self) -> None:
		deal = frappe.get_doc({"doctype": "CRM Deal", "organization_name": "Meta Leadless Org"}).insert(
			ignore_permissions=True
		)
		self.assertFalse(outbound.has_conversations("CRM Deal", deal.name))
		conversation = self.start_conversation()
		outbound.get_threads("CRM Lead", conversation.reference_name)
		(thread,) = outbound.get_threads("CRM Lead", conversation.reference_name)
		self.assertEqual(thread["name"], conversation.name)

	def test_deal_owner_notified_after_relinking(self) -> None:
		conversation = self.start_conversation()
		deal = frappe.get_doc(
			{
				"doctype": "CRM Deal",
				"lead": conversation.reference_name,
				"organization_name": "Meta Owner Org",
				"deal_owner": SALES_USER,
			}
		).insert(ignore_permissions=True)
		conversation.reference_doctype = "CRM Deal"
		conversation.reference_name = deal.name
		conversation.save()
		conversation.save()  # no relink: nothing moves
		self.deliver(self.payload(self.text_event("about the deal")))
		self.assertTrue(
			frappe.db.exists(
				"CRM Notification",
				{"to_user": SALES_USER, "type": common.NOTIFICATION_TYPE, "notification_type_doc": conversation.name},
			)
		)

	# ------------------------------------------------------------ events and scheduler

	def test_processed_event_is_left_alone(self) -> None:
		self.profile()
		name = self.deliver(self.payload(self.text_event("once only")))
		inbound.process_event(name)
		self.assertEqual(frappe.db.get_value(common.WEBHOOK_EVENT, name, ["status", "attempts"]), ("Processed", 1))

	def store(self, payload: dict[str, Any], status: str = "Pending", days_old: int = 0) -> str:
		event = frappe.get_doc(
			{"doctype": common.WEBHOOK_EVENT, "payload": json.dumps(payload), "status": status}
		).insert(ignore_permissions=True)
		if days_old:
			frappe.db.set_value(
				common.WEBHOOK_EVENT,
				event.name,
				"creation",
				now_datetime() - timedelta(days=days_old),
				update_modified=False,
			)
		return event.name

	def test_retry_pending_takes_only_events_left_pending(self) -> None:
		self.profile()
		stale = self.store(self.payload(self.text_event("lost job")), days_old=1)
		fresh = self.store(self.payload(self.text_event("job still queued", psid=new_id())))
		inbound.retry_pending()
		self.assertEqual(frappe.db.get_value(common.WEBHOOK_EVENT, stale, "status"), "Processed")
		self.assertEqual(frappe.db.get_value(common.WEBHOOK_EVENT, fresh, "status"), "Pending")

	def test_purge_keeps_failed_pending_and_recent_events(self) -> None:
		empty = {"object": "page", "entry": []}
		old_done = self.store(empty, status="Processed", days_old=40)
		old_failed = self.store(empty, status="Failed", days_old=40)
		new_done = self.store(empty, status="Processed")
		frappe.db.set_single_value(common.SETTINGS, "keep_events_days", 0)
		frappe.clear_cache(doctype=common.SETTINGS)
		try:
			inbound.purge_events()
			self.assertTrue(frappe.db.exists(common.WEBHOOK_EVENT, old_done))
		finally:
			frappe.db.set_single_value(common.SETTINGS, "keep_events_days", 30)
			frappe.clear_cache(doctype=common.SETTINGS)
		inbound.purge_events()
		self.assertFalse(frappe.db.exists(common.WEBHOOK_EVENT, old_done))
		self.assertTrue(frappe.db.exists(common.WEBHOOK_EVENT, old_failed))
		self.assertTrue(frappe.db.exists(common.WEBHOOK_EVENT, new_done))

	def test_deliveries_postbacks_and_strangers_reads_store_nothing(self) -> None:
		at = ms(now_datetime())
		events = [
			{
				"sender": {"id": self.psid},
				"recipient": {"id": self.page_id},
				"timestamp": at,
				"delivery": {"watermark": at},
			},
			{
				"sender": {"id": self.psid},
				"recipient": {"id": self.page_id},
				"timestamp": at,
				"postback": {"title": "Start", "payload": "GET_STARTED"},
			},
			{"sender": {"id": new_id()}, "recipient": {"id": self.page_id}, "timestamp": at, "read": {"watermark": at}},
		]
		self.assert_processed(self.deliver(self.payload(*events)))
		self.assertIsNone(self.conversation())

	def test_profile_not_asked_for_when_lookups_are_off(self) -> None:
		frappe.db.set_single_value(common.SETTINGS, "fetch_profiles", 0)
		frappe.clear_cache(doctype=common.SETTINGS)
		try:
			self.deliver(self.payload(self.text_event("no lookup")))
		finally:
			frappe.db.set_single_value(common.SETTINGS, "fetch_profiles", 1)
			frappe.clear_cache(doctype=common.SETTINGS)
		self.assertEqual(self.graph.calls, [])
		self.assertEqual(self.conversation().participant_name, f"Messenger contact {self.psid[-4:]}")

	def test_attachments_left_as_labels_when_not_copied(self) -> None:
		self.profile()
		event = self.text_event(None)
		event["message"] = {
			"mid": f"m_{new_id()}",
			"attachments": [
				{"type": "sticker", "payload": {"sticker_id": 369239263222822}},
				{"type": "file", "payload": {}},
			],
		}
		self.assert_processed(self.deliver(self.payload(event)))
		frappe.db.set_single_value(common.SETTINGS, "download_attachments", 0)
		frappe.clear_cache(doctype=common.SETTINGS)
		try:
			self.assert_processed(self.deliver(self.payload(self.image_event("https://scontent.example/off.jpg"))))
		finally:
			frappe.db.set_single_value(common.SETTINGS, "download_attachments", 1)
			frappe.clear_cache(doctype=common.SETTINGS)
		names = [m.name for m in self.messages(self.conversation().name)]
		self.assertEqual(len(names), 2)
		self.assertFalse(
			frappe.get_all("File", filters={"attached_to_doctype": "Communication", "attached_to_name": ("in", names)})
		)

	def test_file_extension_from_content_type(self) -> None:
		self.assertEqual(inbound.extension("image/jpeg; charset=binary"), ".jpg")
		self.assertEqual(inbound.extension(None), "")
		self.assertEqual(inbound.extension("application/x-meta-unknown"), "")

	# ------------------------------------------------------------ webhook, settings and channels

	def test_event_acknowledged_but_not_stored_while_turned_off(self) -> None:
		body = json.dumps(self.payload(self.text_event("while off"))).encode()
		before = frappe.db.count(common.WEBHOOK_EVENT)
		frappe.db.set_single_value(common.SETTINGS, "enabled", 0)
		frappe.clear_cache(doctype=common.SETTINGS)
		try:
			response = self.call_webhook("POST", body, {webhook.SIGNATURE_HEADER: expected_signature(APP_SECRET, body)})
		finally:
			frappe.db.set_single_value(common.SETTINGS, "enabled", 1)
			frappe.clear_cache(doctype=common.SETTINGS)
		self.assertEqual((response.status_code, response.get_data(as_text=True)), (200, webhook.ACK_BODY))
		self.assertEqual(frappe.db.count(common.WEBHOOK_EVENT), before)

	def test_live_graph_client_uses_the_configured_version(self) -> None:
		common.set_graph_client(None)
		client = common.graph()
		self.assertIsInstance(client, GraphClient)
		self.assertEqual(client.api_version, frappe.get_single(common.SETTINGS).api_version)

	def test_install_refills_what_was_removed(self) -> None:
		frappe.db.set_single_value(common.SETTINGS, "lead_source", None)
		frappe.db.delete("Singles", {"doctype": common.SETTINGS, "field": "max_attachment_mb"})
		frappe.db.delete("CRM Lead Source", {"name": common.LEAD_SOURCE})
		frappe.db.delete("Property Setter", {"doc_type": "CRM Notification", "field_name": "type"})
		frappe.clear_cache(doctype="CRM Notification")
		frappe.clear_cache(doctype=common.SETTINGS)
		install.ensure()
		frappe.clear_cache(doctype=common.SETTINGS)
		settings = frappe.get_single(common.SETTINGS)
		self.assertEqual((settings.lead_source, settings.max_attachment_mb), (common.LEAD_SOURCE, 25))
		self.assertTrue(frappe.db.exists("CRM Lead Source", common.LEAD_SOURCE))
		self.assertIn(common.NOTIFICATION_TYPE, frappe.get_meta("CRM Notification").get_options("type"))
		self.assertEqual(
			frappe.db.get_value("Property Setter", {"doc_type": "CRM Notification", "field_name": "type"}, "module"),
			install.MODULE,
		)

	def test_unique_conversation_index_is_idempotent(self) -> None:
		meta_conversation.on_doctype_update()
		meta_conversation.on_doctype_update()
		self.assertTrue(
			frappe.db.sql("show index from `tabMeta Conversation` where Key_name = %s", ("unique_channel_participant",))
		)

	def test_graph_failure_that_is_not_meta_leaves_the_event_pending(self) -> None:
		"""Nothing answers the profile lookup, so the fake transport fails the way a broken network would:
		the event stays Pending for the scheduler with the error recorded."""
		name = self.deliver(self.payload(self.text_event("no answer")))
		status, error = frappe.db.get_value(common.WEBHOOK_EVENT, name, ["status", "error"])
		self.assertEqual(status, "Pending")
		self.assertIn("unexpected Graph call", error)

	def test_lists_and_links_show_names_not_hashes(self) -> None:
		"""Conversations are titled by the person ("Messenger contact <last 4 of the PSID>" while Meta withholds
		the name), channels by Page and platform ("Page <last 4 of the Page ID>" while no name is entered), webhook
		events by what arrived for which Page and when; every title shows wherever the record is linked."""
		psid = new_id()
		unnamed = frappe.get_doc(
			{"doctype": common.CONVERSATION, "channel": self.channel.name, "participant_id": psid}
		).insert(ignore_permissions=True)
		self.assertEqual(unnamed.participant_name, f"Messenger contact {psid[-4:]}")
		page_id = new_id()
		channel = frappe.get_doc({"doctype": common.CHANNEL, "page_id": page_id, "access_token": PAGE_TOKEN}).insert(
			ignore_permissions=True
		)
		self.assertFalse(channel.page_name)
		self.assertEqual(channel.title, f"Page {page_id[-4:]} (Messenger)")
		self.assertEqual(self.channel.title, "Test Page (Messenger)")
		for doctype, title_field in (
			(common.CONVERSATION, "participant_name"),
			(common.CHANNEL, "title"),
			(common.WEBHOOK_EVENT, "title"),
		):
			meta = frappe.get_meta(doctype)
			self.assertEqual((meta.title_field, meta.show_title_field_in_link), (title_field, 1))

		self.profile()
		event = frappe.get_doc(common.WEBHOOK_EVENT, self.deliver(self.payload(self.text_event("hi"))))
		self.assertRegex(event.title, r"^page/message · Test Page \(Messenger\) · \d{4}-\d\d-\d\d \d\d:\d\d:\d\d$")
		stranger = self.payload(self.text_event("hi"))
		stranger["entry"][0]["id"] = "42"
		for payload, title in (
			(json.dumps(stranger), r"^page/message · 42 · "),
			("not json", r"^unreadable · no Page · "),
		):
			stored = frappe.get_doc({"doctype": common.WEBHOOK_EVENT, "payload": payload}).insert(
				ignore_permissions=True
			)
			self.assertRegex(stored.title, title)

	# ------------------------------------------------------------ lead origin (crm_multi_company's fields)

	def test_message_from_an_ad_gives_the_lead_its_campaign(self) -> None:
		self.profile()
		event = self.text_event("Is this still on?")
		event["message"]["referral"] = {
			"ref": "spring-promo",
			"ad_id": "6045246247433",
			"source": "ADS",
			"type": "OPEN_THREAD",
		}
		self.assert_processed(self.deliver(self.payload(event)))
		conversation = self.conversation()
		self.assertEqual(
			(conversation.referral_source, conversation.referral_ref, conversation.referral_ad_id),
			("ADS", "spring-promo", "6045246247433"),
		)
		self.assertEqual(conversation.reference_doctype, common.LEAD)
		# This site has no crm_multi_company, so CRM Lead has none of its fields and none are set.
		self.assertEqual(inbound.lead_origin(conversation), {})
		frappe.db.set_value(common.CHANNEL, self.channel.name, {"business": "Zephyrex", "lead_type": "Sales Prospect"})
		with patch.object(inbound, "lead_has_field", return_value=True):
			self.assertEqual(
				inbound.lead_origin(conversation),
				{
					"crm_business": "Zephyrex",
					"cmc_lead_type": "Sales Prospect",
					"cmc_form": "Messenger: Test Page",
					"cmc_utm_campaign": "spring-promo",
					"cmc_utm_source": "facebook",
					"cmc_utm_medium": "messenger",
				},
			)
			conversation.referral_ref = None
			self.assertEqual(inbound.lead_origin(conversation)["cmc_utm_campaign"], "ad 6045246247433")
			for field in ("referral_source", "referral_ad_id"):
				conversation.set(field, None)
			self.assertEqual(
				inbound.lead_origin(conversation),
				{"crm_business": "Zephyrex", "cmc_lead_type": "Sales Prospect", "cmc_form": "Messenger: Test Page"},
			)

	def test_get_started_referral_is_kept_until_the_lead_and_never_after(self) -> None:
		self.profile()
		at = now_datetime()

		def referral(seconds: int, **body: Any) -> dict[str, Any]:
			return {
				"sender": {"id": self.psid},
				"recipient": {"id": self.page_id},
				"timestamp": ms(at + timedelta(seconds=seconds)),
				**body,
			}

		get_started = referral(
			0,
			postback={
				"title": "Get Started",
				"payload": "GET_STARTED",
				"referral": {"ref": "booth-qr", "source": "SHORTLINK", "type": "OPEN_THREAD"},
			},
		)
		self.assert_processed(self.deliver(self.payload(get_started)))
		conversation = self.conversation()
		self.assertEqual(conversation.referral_ref, "booth-qr")
		self.assertFalse(conversation.reference_name)
		self.deliver(self.payload(self.text_event("Hi", at=at + timedelta(seconds=1))))
		self.assertTrue(self.conversation().reference_name)
		later = referral(2, referral={"ref": "later-ad", "source": "ADS", "type": "OPEN_THREAD"})
		self.assert_processed(self.deliver(self.payload(later)))
		self.assertEqual(self.conversation().referral_ref, "booth-qr")

	def test_lead_source_goes_only_over_empty_or_generic_stamps(self) -> None:
		for current in (None, "", "Web Form", "Website"):
			self.assertEqual(inbound.lead_source(current), common.LEAD_SOURCE)
		self.assertEqual(inbound.lead_source("Referral"), "Referral")

		def configure(source: str | None) -> None:
			frappe.db.set_single_value(common.SETTINGS, "lead_source", source)
			frappe.clear_cache(doctype=common.SETTINGS)

		self.addCleanup(configure, common.LEAD_SOURCE)
		# A configured source that doesn't exist yet is made on first use; an empty setting means ours.
		configure("Messenger Ads")
		self.assertFalse(frappe.db.exists("CRM Lead Source", "Messenger Ads"))
		self.assertEqual(inbound.lead_source(None), "Messenger Ads")
		self.assertTrue(frappe.db.exists("CRM Lead Source", "Messenger Ads"))
		configure(None)
		self.assertEqual(inbound.lead_source("Website"), common.LEAD_SOURCE)

	def test_conversation_needs_both_halves_of_its_link(self) -> None:
		conversation = self.start_conversation()
		conversation.reference_name = None
		with self.assertRaisesRegex(frappe.ValidationError, "Choose both"):
			conversation.save()

	# ------------------------------------------------------------ Instagram

	def link_instagram(self) -> str:
		account = new_id()
		self.channel.set("instagram_account_id", account)
		self.channel.save(ignore_permissions=True)
		return account

	def instagram_payload(self, account: str, *events: dict[str, Any]) -> dict[str, Any]:
		return {
			"object": "instagram",
			"entry": [{"id": account, "time": ms(now_datetime()), "messaging": list(events)}],
		}

	def instagram_event(self, account: str, igsid: str, text: str, mid: str) -> dict[str, Any]:
		return {
			"sender": {"id": igsid},
			"recipient": {"id": account},
			"timestamp": ms(now_datetime()),
			"message": {"mid": mid, "text": text},
		}

	def instagram_read(self, account: str, igsid: str, mid: str) -> dict[str, Any]:
		return {
			"sender": {"id": igsid},
			"recipient": {"id": account},
			"timestamp": ms(now_datetime()) + 1000,
			"read": {"mid": mid},
		}

	def require(self, psid: str) -> MetaConversation:
		conversation = self.conversation(psid)
		assert conversation is not None
		return conversation

	def test_instagram_dm_lands_on_the_pages_channel_as_an_instagram_lead(self) -> None:
		account = self.link_instagram()
		igsid = new_id()
		self.graph.answers.append(Response(200, {"name": "Grace Hopper", "username": "amazinggrace", "id": igsid}))
		self.assert_processed(
			self.deliver(self.instagram_payload(account, self.instagram_event(account, igsid, "Price?", "ig_1")))
		)
		self.assertEqual(self.graph.calls[-1][2]["fields"], "name,username")
		conversation = self.require(igsid)
		self.assertEqual((conversation.platform, conversation.participant_name), ("Instagram", "Grace Hopper"))
		lead = str(conversation.reference_name)
		self.assertEqual(frappe.db.get_value(common.LEAD, lead, "source"), common.INSTAGRAM_LEAD_SOURCE)
		(message,) = self.messages(str(conversation.name))
		subject = frappe.db.get_value(common.COMMUNICATION, message["name"], "subject")
		self.assertEqual(subject, "Instagram: Grace Hopper")
		with patch.object(inbound, "lead_has_field", return_value=True):
			conversation.referral_ref = "story-link"
			origin = inbound.lead_origin(conversation)
		self.assertEqual(
			(origin["cmc_form"], origin["cmc_utm_source"], origin["cmc_utm_medium"]),
			("Instagram: Test Page", "instagram", "instagram"),
		)

		# A reply goes out through the Page, to the Instagram-scoped ID.
		self.graph.answers.append(Response(200, {"recipient_id": igsid, "message_id": "ig_reply"}))
		outbound.send_message(str(conversation.name), "It's $40")
		self.assertEqual(self.graph.calls[-1][1], f"https://graph.facebook.com/v27.0/{self.page_id}/messages")
		self.assertEqual(self.last_body()["recipient"], {"id": igsid})

		# Instagram's read receipt names the message read: it and everything sent before it are read.
		self.assert_processed(
			self.deliver(self.instagram_payload(account, self.instagram_read(account, igsid, "ig_reply")))
		)
		sent = self.messages(str(conversation.name))[-1]
		self.assertEqual((sent["read_by_recipient"], sent["delivery_status"]), (1, "Read"))
		self.assert_processed(
			self.deliver(self.instagram_payload(account, self.instagram_read(account, igsid, "ig_never_sent")))
		)

		payload = json.dumps(self.instagram_payload(account, self.instagram_read(account, igsid, "ig_reply")))
		stored = frappe.get_doc({"doctype": common.WEBHOOK_EVENT, "payload": payload}).insert(ignore_permissions=True)
		title = frappe.db.get_value(common.WEBHOOK_EVENT, str(stored.name), "title")
		self.assertIn("Test Page (Messenger, Instagram)", str(title))

	def test_instagram_names_from_username_or_the_ids_tail(self) -> None:
		account = self.link_instagram()
		by_username, unnamed = new_id(), new_id()
		self.graph.answers.append(Response(200, {"username": "nwoutdoor", "id": by_username}))
		self.deliver(self.instagram_payload(account, self.instagram_event(account, by_username, "hi", "ig_2")))
		self.assertEqual(self.require(by_username).participant_name, "@nwoutdoor")
		self.graph.answers.append(Response(200, {}))
		self.deliver(self.instagram_payload(account, self.instagram_event(account, unnamed, "hi", "ig_3")))
		conversation = self.require(unnamed)
		self.assertEqual(conversation.participant_name, f"Instagram contact {unnamed[-4:]}")
		lead = str(conversation.reference_name)
		self.assertEqual(frappe.db.get_value(common.LEAD, lead, "first_name"), "Instagram")

	def test_instagram_referral_and_unknown_account(self) -> None:
		account = self.link_instagram()
		igsid = new_id()
		self.graph.answers.append(Response(200, {"name": "Ada", "id": igsid}))
		referral = {
			"sender": {"id": igsid},
			"recipient": {"id": account},
			"timestamp": ms(now_datetime()),
			"referral": {"ref": "ig-bio", "source": "SHORTLINK", "type": "OPEN_THREAD"},
		}
		self.assert_processed(self.deliver(self.instagram_payload(account, referral)))
		conversation = self.require(igsid)
		self.assertEqual((conversation.platform, conversation.referral_ref), ("Instagram", "ig-bio"))
		stranger = self.deliver(self.instagram_payload("42", self.instagram_event("42", new_id(), "hi", "ig_4")))
		error = frappe.db.get_value(common.WEBHOOK_EVENT, stranger, "error")
		self.assertIn("No enabled Meta Channel for Page, Instagram account or WhatsApp number 42", str(error))

	def test_lead_source_for_instagram_is_instagram(self) -> None:
		self.assertEqual(inbound.lead_source(None, common.INSTAGRAM), common.INSTAGRAM_LEAD_SOURCE)
		self.assertEqual(inbound.lead_source("Referral", common.INSTAGRAM), "Referral")


class TestMetaConversationSchema(schema.SchemaCase):
	DOCTYPE = "Meta Conversation"
