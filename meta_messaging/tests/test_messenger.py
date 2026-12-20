# SPDX-License-Identifier: AGPL-3.0-or-later
"""Integration tests on a real site (``bench --site <site> run-tests --app meta_messaging``): the webhook's signature
gate, Messenger and Instagram messages into the conversations inbox (leads, Communications, echoes, attachments,
read receipts, referrals), and replies through the Page inside the 24-hour or 7-day human agent window.

Meta's Graph API is replaced by a recording transport that answers with the documented response shapes
(``tests/test_graph.py`` checks the request shapes); every other part, the conversations inbox included, is real on
a real DB. The inbox's own behaviour (dedup, relinking, access, notifications, retries) is tested in conversations."""

from __future__ import annotations

import base64
import json
import secrets
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, cast
from unittest.mock import patch
from zoneinfo import ZoneInfo

from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request
from werkzeug.wrappers import Response as WerkzeugResponse

import frappe
from conversations import common as inbox
from conversations import inbound as inbox_inbound
from conversations import outbound as inbox_outbound
from conversations.conversations.doctype.conversation.conversation import Conversation
from frappe.tests import IntegrationTestCase
from frappe.utils import get_system_timezone, now_datetime
from meta_messaging import common, inbound, webhook
from meta_messaging.events import MessageEvent, parse_payload
from meta_messaging.graph import Download, GraphClient, Response
from meta_messaging.signature import expected_signature

if TYPE_CHECKING:
	from frappe.model.document import Document

APP_SECRET = "test-app-secret"
VERIFY_TOKEN = "test-verify-token"
PAGE_TOKEN = "test-page-token"
SALES_USER = "meta-sales@example.com"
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
		self.calls: list[tuple[str, str, dict[str, str], Mapping[str, object] | None]] = []
		self.files: dict[str, Download] = {}
		self.download_headers: list[dict[str, str]] = []

	def transport(
		self, method: str, url: str, params: Mapping[str, str], body: Mapping[str, object] | None, timeout: float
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


def configure(doctype: str, **values: object) -> None:
	settings = frappe.get_single(doctype)
	settings.update(values)
	settings.save(ignore_permissions=True)
	frappe.clear_cache(doctype=doctype)


def deliver(payload: dict[str, object] | str) -> str:
	"""A webhook body stored as the inbox's Inbound Event for Meta Channel and processed now."""
	body = payload if isinstance(payload, str) else json.dumps(payload)
	event = frappe.get_doc({"doctype": inbox.INBOUND_EVENT, "channel": common.CHANNEL, "payload": body})
	event.insert(ignore_permissions=True)
	inbox_inbound.process_event(str(event.name))
	return str(event.name)


def event_state(name: str) -> dict[str, object]:
	return dict(frappe.db.get_value(inbox.INBOUND_EVENT, name, ["status", "error", "title"], as_dict=True) or {})


def messages(conversation: str) -> list[dict[str, object]]:
	return [
		dict(row)
		for row in frappe.get_all(
			inbox.COMMUNICATION,
			filters={inbox.CONVERSATION_FIELD: conversation},
			fields=[
				"name",
				"subject",
				"sent_or_received",
				"content",
				"reference_doctype",
				"reference_name",
				"sender",
				"sender_full_name",
				"delivery_status",
				"read_by_recipient",
				"communication_medium",
				inbox.MESSAGE_ID_FIELD,
			],
			order_by="communication_date asc",
		)
	]


def send(conversation: str, text: str = "", **extras: str) -> dict[str, str]:
	return inbox_outbound.send_message(conversation, text, json.dumps(extras))


class TestMetaMessaging(IntegrationTestCase):
	@classmethod
	def setUpClass(cls) -> None:
		super().setUpClass()
		configure(common.SETTINGS, enabled=1, app_secret=APP_SECRET, verify_token=VERIFY_TOKEN, fetch_profiles=1)
		configure(inbox.SETTINGS, enabled=1, create_leads=1, download_attachments=1, max_attachment_mb=1)
		make_sales_user(SALES_USER, "Meta Sales")
		admin = frappe.db.get_value("User", "Administrator", "email")
		cls.admin_address: str | None = cast("str | None", admin)

	def setUp(self) -> None:
		self.graph: Graph = Graph()
		common.set_graph_client(GraphClient(transport=self.graph.transport, downloader=self.graph.downloader))
		self.page_id: str = new_id()
		self.channel: Document = frappe.get_doc(
			{
				"doctype": common.CHANNEL,
				"page_id": self.page_id,
				"page_name": "Test Page",
				"access_token": PAGE_TOKEN,
				"lead_owner": SALES_USER,
			}
		).insert(ignore_permissions=True)
		self.psid: str = new_id()

	def tearDown(self) -> None:
		common.set_graph_client(None)
		frappe.set_user("Administrator")

	# ------------------------------------------------------------ helpers

	def payload(self, *events: Mapping[str, object]) -> dict[str, object]:
		return {
			"object": "page",
			"entry": [{"id": self.page_id, "time": ms(now_datetime()), "messaging": list(events)}],
		}

	def text_event(
		self, text: str | None, mid: str | None = None, at: datetime | None = None, psid: str | None = None
	) -> dict[str, object]:
		return {
			"sender": {"id": psid or self.psid},
			"recipient": {"id": self.page_id},
			"timestamp": ms(at or now_datetime()),
			"message": {"mid": mid or f"m_{new_id()}", "text": text},
		}

	def echo(self, mid: str, text: str) -> dict[str, object]:
		return {
			"sender": {"id": self.page_id},
			"recipient": {"id": self.psid},
			"timestamp": ms(now_datetime()),
			"message": {"is_echo": True, "app_id": 26390203743090, "mid": mid, "text": text},
		}

	def processed(self, payload: dict[str, object]) -> str:
		name = deliver(payload)
		state = event_state(name)
		self.assertEqual(state["status"], "Processed", cast("str", state["error"]))
		return name

	def profile(self, first: str = "Ada", last: str = "Lovelace") -> None:
		self.graph.answers.append(Response(200, {"first_name": first, "last_name": last, "id": self.psid}))

	def conversation(self, psid: str | None = None) -> Conversation | None:
		name = inbox_inbound.find_conversation(common.CHANNEL, str(self.channel.name), psid or self.psid)
		return cast(Conversation, frappe.get_doc(inbox.CONVERSATION, name)) if name else None

	def require(self, psid: str | None = None) -> Conversation:
		conversation = self.conversation(psid)
		assert conversation is not None
		return conversation

	def started(self, minutes_ago: int = 5) -> Conversation:
		self.profile()
		self.processed(self.payload(self.text_event("hello?", at=now_datetime() - timedelta(minutes=minutes_ago))))
		return self.require()

	def posts(self) -> list[tuple[str, str, dict[str, str], Mapping[str, object] | None]]:
		return [call for call in self.graph.calls if call[0] == "POST"]

	def last_body(self) -> Mapping[str, object]:
		body = self.graph.calls[-1][3]
		assert body is not None
		return body

	def call_webhook(
		self,
		method: str,
		body: bytes = b"",
		headers: dict[str, str] | None = None,
		query: dict[str, str] | None = None,
	) -> WerkzeugResponse:
		frappe.local.request = Request(
			EnvironBuilder(
				method=method,
				data=body,
				headers=list((headers or {}).items()),
				query_string=query,
				content_type="application/json",
			).get_environ()
		)
		try:
			return webhook.receive()
		finally:
			frappe.local.request = None

	def signed(self, body: bytes) -> WerkzeugResponse:
		return self.call_webhook("POST", body, {webhook.SIGNATURE_HEADER: expected_signature(APP_SECRET, body)})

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
		before = frappe.db.count(inbox.INBOUND_EVENT)
		for header in (None, "sha256=" + "0" * 64, expected_signature("wrong-secret", body)):
			response = self.call_webhook("POST", body, {webhook.SIGNATURE_HEADER: header} if header else {})
			self.assertEqual(response.status_code, 403)
		self.assertEqual(frappe.db.count(inbox.INBOUND_EVENT), before)

	def test_signed_event_stored_raw_for_the_inbox_and_acknowledged(self) -> None:
		body = json.dumps(self.payload(self.text_event("café")), ensure_ascii=True).encode()
		response = self.signed(body)
		self.assertEqual((response.status_code, response.get_data(as_text=True)), (200, webhook.ACK_BODY))
		stored = frappe.get_last_doc(inbox.INBOUND_EVENT)
		stored_as = (stored.get("payload"), stored.get("status"), stored.get("channel"))
		self.assertEqual(stored_as, (body.decode(), "Pending", common.CHANNEL))
		self.assertRegex(
			str(stored.get("title")), r"^page/message · Test Page \(Messenger\) · \d{4}-\d\d-\d\d \d\d:\d\d:\d\d$"
		)

	def test_event_acknowledged_but_not_stored_while_turned_off(self) -> None:
		body = json.dumps(self.payload(self.text_event("while off"))).encode()
		before = frappe.db.count(inbox.INBOUND_EVENT)
		for doctype in (common.SETTINGS, inbox.SETTINGS):
			configure(doctype, enabled=0)
			try:
				response = self.signed(body)
			finally:
				configure(doctype, enabled=1)
			self.assertEqual((response.status_code, response.get_data(as_text=True)), (200, webhook.ACK_BODY))
		self.assertEqual(frappe.db.count(inbox.INBOUND_EVENT), before)

	def test_event_titles(self) -> None:
		stranger = self.payload(self.text_event("hi"))
		cast("list[dict[str, object]]", stranger["entry"])[0]["id"] = "42"
		self.assertEqual(inbound.title(json.dumps(stranger)), "page/message · 42")
		self.assertEqual(inbound.title("not json"), "unreadable · no Page")
		self.assertEqual(inbound.title(json.dumps(self.payload())), "page · Test Page (Messenger)")

	def test_live_graph_client_uses_the_configured_version(self) -> None:
		common.set_graph_client(None)
		client = common.graph()
		self.assertIsInstance(client, GraphClient)
		self.assertEqual(client.api_version, frappe.get_single(common.SETTINGS).get("api_version"))

	# ------------------------------------------------------------ inbound

	def test_first_message_creates_conversation_lead_and_received_chat(self) -> None:
		self.profile()
		mid = f"m_{new_id()}"
		self.processed(self.payload(self.text_event("Do you <b>ship</b> to Edmonton?", mid=mid)))
		conversation = self.require()
		self.assertEqual((conversation.platform, conversation.participant_name), ("Messenger", "Ada Lovelace"))
		self.assertEqual(conversation.reference_doctype, common.LEAD)
		self.assertTrue(conversation.unread)
		lead = frappe.get_doc(common.LEAD, str(conversation.reference_name))
		self.assertEqual(
			(lead.get("first_name"), lead.get("last_name"), lead.get("source"), lead.get("lead_owner")),
			("Ada", "Lovelace", common.LEAD_SOURCE, SALES_USER),
		)
		self.assertIsNone(lead.get("mobile_no"))
		(message,) = messages(str(conversation.name))
		self.assertEqual(
			(message["sent_or_received"], message["communication_medium"], message[inbox.MESSAGE_ID_FIELD]),
			("Received", "Chat", mid),
		)
		self.assertEqual(message["subject"], "Messenger: Ada Lovelace")
		self.assertIn("&lt;b&gt;ship&lt;/b&gt;", cast("str", message["content"]))
		# The profile was asked for with the Page token.
		self.assertEqual(self.graph.calls[0][2]["access_token"], PAGE_TOKEN)

	def test_message_shows_in_crm_lead_activity(self) -> None:
		from crm.api.activities import get_activities

		self.profile()
		self.processed(self.payload(self.text_event("timeline check")))
		activities = cast("list[dict[str, object]]", get_activities(str(self.require().reference_name))[0])
		self.assertTrue(
			any(
				a.get("activity_type") == "communication"
				and "timeline check" in (cast("dict[str, str | None]", a["data"])["content"] or "")
				for a in activities
			)
		)

	def test_unnamed_when_meta_withholds_the_profile(self) -> None:
		self.graph.answers.append(
			Response(400, {"error": {"message": "(#230) Requires pages_messaging permission", "code": 230}})
		)
		self.processed(self.payload(self.text_event("hi")))
		conversation = self.require()
		self.assertEqual(conversation.participant_name, f"Messenger contact {self.psid[-4:]}")
		lead = frappe.get_doc(common.LEAD, str(conversation.reference_name))
		self.assertEqual((lead.get("first_name"), lead.get("last_name")), ("Messenger", f"contact {self.psid[-4:]}"))

	def test_profile_not_asked_for_when_lookups_are_off(self) -> None:
		configure(common.SETTINGS, fetch_profiles=0)
		try:
			self.processed(self.payload(self.text_event("no lookup")))
		finally:
			configure(common.SETTINGS, fetch_profiles=1)
		self.assertEqual(self.graph.calls, [])
		self.assertEqual(self.require().participant_name, f"Messenger contact {self.psid[-4:]}")

	def test_echo_from_meta_inbox_recorded_as_sent(self) -> None:
		self.started()
		self.processed(self.payload(self.echo(f"m_{new_id()}", "answered in Meta's inbox")))
		received, sent = messages(str(self.require().name))
		self.assertEqual((received["sent_or_received"], sent["sent_or_received"]), ("Received", "Sent"))
		self.assertEqual(sent["sender_full_name"], "Page (Meta inbox)")
		self.assertIn("answered in Meta", cast("str", sent["content"]))

	def test_attachment_copied_from_its_url_and_labels_kept(self) -> None:
		self.profile()
		url = "https://scontent.example/photo.jpg"
		# A real JPEG: Frappe strips EXIF from uploaded JPEGs through PIL.
		self.graph.files[url] = Download(base64.b64decode(TINY_JPEG), "image/jpeg")
		event = self.text_event(None)
		event["message"] = {
			"mid": f"m_{new_id()}",
			"attachments": [
				{"type": "image", "payload": {"url": url}},
				{"type": "sticker", "payload": {"sticker_id": 369239263222822}},
				{"type": "ig_reel", "payload": {}},
			],
		}
		self.processed(self.payload(event))
		(message,) = messages(str(self.require().name))
		(file,) = frappe.get_all(
			"File",
			filters={"attached_to_doctype": "Communication", "attached_to_name": message["name"]},
			fields=["file_url", "is_private"],
		)
		self.assertTrue(file.get("is_private"))
		self.assertIn(str(file.get("file_url")), cast("str", message["content"]))
		self.assertIn("<p>[Sticker]</p>", cast("str", message["content"]))
		self.assertIn("<p>[Shared reel]</p>", cast("str", message["content"]))
		self.assertEqual(self.graph.download_headers, [{}])

	def test_unknown_page_fails_the_event_at_once(self) -> None:
		payload = self.payload(self.text_event("lost"))
		cast("list[dict[str, object]]", payload["entry"])[0]["id"] = new_id()
		state = event_state(deliver(payload))
		self.assertEqual(state["status"], "Failed")
		self.assertIn("No enabled Meta Channel", cast("str", state["error"]))

	def test_graph_failure_that_is_not_meta_leaves_the_event_pending(self) -> None:
		"""Nothing answers the profile lookup, so the fake transport fails the way a broken network would."""
		state = event_state(deliver(self.payload(self.text_event("no answer"))))
		self.assertEqual(state["status"], "Pending")
		self.assertIn("unexpected Graph call", cast("str", state["error"]))

	def test_read_receipt_marks_sent_messages_read(self) -> None:
		conversation = self.started()
		self.graph.answers.append(Response(200, {"recipient_id": self.psid, "message_id": "m_to_read"}))
		send(str(conversation.name), "read me")
		read = {
			"sender": {"id": self.psid},
			"recipient": {"id": self.page_id},
			"timestamp": ms(now_datetime()) + 1000,
			"read": {"watermark": ms(now_datetime()) + 1000},
		}
		self.processed(self.payload(read))
		sent = messages(str(conversation.name))[-1]
		self.assertEqual((sent["read_by_recipient"], sent["delivery_status"]), (1, "Read"))

	def test_deliveries_postbacks_and_strangers_reads_store_nothing(self) -> None:
		at = ms(now_datetime())
		envelope = {"sender": {"id": self.psid}, "recipient": {"id": self.page_id}, "timestamp": at}
		events = [
			{**envelope, "delivery": {"watermark": at}},
			{**envelope, "postback": {"title": "Start", "payload": "GET_STARTED"}},
			{"sender": {"id": new_id()}, "recipient": {"id": self.page_id}, "timestamp": at, "read": {"watermark": at}},
		]
		self.processed(self.payload(*events))
		self.assertIsNone(self.conversation())

	# ------------------------------------------------------------ referrals (crm_multi_company's lead origin)

	def test_message_from_an_ad_gives_the_conversation_its_origin(self) -> None:
		self.profile()
		event = self.text_event("Is this still on?")
		cast("dict[str, object]", event["message"])["referral"] = {
			"ref": "spring-promo",
			"ad_id": "6045246247433",
			"source": "ADS",
		}
		self.processed(self.payload(event))
		conversation = self.require()
		self.assertEqual(
			(conversation.origin_source, conversation.origin_ref, conversation.origin_ad_id),
			("ADS", "spring-promo", "6045246247433"),
		)
		(parsed,) = parse_payload(self.payload(event))
		assert isinstance(parsed, MessageEvent)
		message = inbound.message(str(self.channel.name), common.MESSENGER, parsed)
		with patch.object(inbox_inbound, "lead_has_field", return_value=True):
			origin = inbox_inbound.lead_origin(conversation, message)
		self.assertEqual(
			origin,
			{
				"cmc_form": "Test Page (Messenger)",
				"cmc_utm_campaign": "spring-promo",
				"cmc_utm_source": "facebook",
				"cmc_utm_medium": "messenger",
			},
		)

	def test_get_started_referral_is_kept_until_the_lead_and_never_after(self) -> None:
		self.profile()
		at = now_datetime()

		def referral(seconds: int, **body: object) -> dict[str, object]:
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
		self.processed(self.payload(get_started))
		conversation = self.require()
		self.assertEqual((conversation.origin_ref, conversation.participant_name), ("booth-qr", "Ada Lovelace"))
		self.assertFalse(conversation.reference_name)
		self.processed(self.payload(self.text_event("Hi", at=at + timedelta(seconds=1))))
		self.assertTrue(self.require().reference_name)
		later = referral(2, referral={"ref": "later-ad", "source": "ADS", "type": "OPEN_THREAD"})
		self.processed(self.payload(later))
		self.assertEqual(self.require().origin_ref, "booth-qr")

	# ------------------------------------------------------------ replies

	def test_reply_inside_window_is_sent_and_its_echo_adds_nothing(self) -> None:
		conversation = self.started()
		self.graph.answers.append(Response(200, {"recipient_id": self.psid, "message_id": "m_reply_1"}))
		send(str(conversation.name), "  Yes, we do.  ")
		method, url, _params, body = self.graph.calls[-1]
		self.assertEqual((method, url), ("POST", f"https://graph.facebook.com/v27.0/{self.page_id}/messages"))
		self.assertEqual(
			body, {"recipient": {"id": self.psid}, "messaging_type": "RESPONSE", "message": {"text": "Yes, we do."}}
		)
		sent = messages(str(conversation.name))[-1]
		self.assertEqual(
			(sent["sent_or_received"], sent[inbox.MESSAGE_ID_FIELD], sent["sender"], sent["delivery_status"]),
			("Sent", "m_reply_1", self.admin_address, "Sent"),
		)
		self.processed(self.payload(self.echo("m_reply_1", "Yes, we do.")))
		self.assertEqual(len(messages(str(conversation.name))), 2)

	def test_threads_show_the_window(self) -> None:
		conversation = self.started()
		(thread,) = inbox_outbound.get_threads(common.LEAD, str(conversation.reference_name))
		self.assertTrue(thread["can_reply"])
		self.assertEqual(thread["extras"], [])
		self.assertIn("You can reply until", thread["html"])

	def test_reply_refused_after_24_hours_without_calling_meta(self) -> None:
		conversation = self.started(minutes_ago=24 * 60 + 1)
		(thread,) = inbox_outbound.get_threads(common.LEAD, str(conversation.reference_name))
		self.assertIn("24-hour reply window is closed", thread["html"])
		with self.assertRaisesRegex(frappe.ValidationError, "24-hour reply window"):
			send(str(conversation.name), "too late")
		self.assertEqual(self.posts(), [])

	def test_human_agent_reply_after_24_hours_is_tagged(self) -> None:
		conversation = self.started(minutes_ago=3 * 24 * 60)
		configure(common.SETTINGS, human_agent_replies=1)
		self.addCleanup(configure, common.SETTINGS, human_agent_replies=0)
		(thread,) = inbox_outbound.get_threads(common.LEAD, str(conversation.reference_name))
		self.assertTrue(thread["can_reply"])
		self.graph.answers.append(Response(200, {"recipient_id": self.psid, "message_id": "m_human"}))
		send(str(conversation.name), "Sorry for the wait")
		self.assertEqual(
			self.last_body(),
			{
				"recipient": {"id": self.psid},
				"messaging_type": "MESSAGE_TAG",
				"message": {"text": "Sorry for the wait"},
				"tag": "HUMAN_AGENT",
			},
		)

	def test_human_agent_reply_inside_24_hours_is_a_standard_one(self) -> None:
		conversation = self.started()
		configure(common.SETTINGS, human_agent_replies=1)
		self.addCleanup(configure, common.SETTINGS, human_agent_replies=0)
		self.graph.answers.append(Response(200, {"recipient_id": self.psid, "message_id": "m_standard"}))
		send(str(conversation.name), "Quick one")
		self.assertEqual(self.last_body()["messaging_type"], "RESPONSE")
		self.assertNotIn("tag", self.last_body())

	def test_human_agent_reply_refused_after_7_days_without_calling_meta(self) -> None:
		conversation = self.started(minutes_ago=7 * 24 * 60 + 1)
		configure(common.SETTINGS, human_agent_replies=1)
		self.addCleanup(configure, common.SETTINGS, human_agent_replies=0)
		(thread,) = inbox_outbound.get_threads(common.LEAD, str(conversation.reference_name))
		self.assertFalse(thread["can_reply"])
		self.assertIn("7-day human agent reply window is closed", thread["html"])
		with self.assertRaisesRegex(frappe.ValidationError, "7-day human agent reply window"):
			send(str(conversation.name), "far too late")
		self.assertEqual(self.posts(), [])

	def test_meta_refusal_surfaces_and_records_nothing(self) -> None:
		conversation = self.started()
		self.graph.answers.append(
			Response(400, {"error": {"message": "(#551) This person isn't available right now.", "code": 551}})
		)
		with self.assertRaisesRegex(frappe.ValidationError, "Messenger refused the message: .*isn't available"):
			send(str(conversation.name), "hello")
		self.assertEqual(len(messages(str(conversation.name))), 1)

	def test_a_template_is_refused_on_messenger(self) -> None:
		conversation = self.started()
		with self.assertRaisesRegex(frappe.ValidationError, "Templates are WhatsApp's"):
			send(str(conversation.name), template="any")
		self.assertEqual(self.posts(), [])

	# ------------------------------------------------------------ Instagram

	def link_instagram(self) -> str:
		account = new_id()
		self.channel.set("instagram_account_id", account)
		self.channel.save(ignore_permissions=True)
		return account

	def instagram_payload(self, account: str, *events: Mapping[str, object]) -> dict[str, object]:
		return {
			"object": "instagram",
			"entry": [{"id": account, "time": ms(now_datetime()), "messaging": list(events)}],
		}

	def instagram_event(self, account: str, igsid: str, text: str, mid: str) -> dict[str, object]:
		return {
			"sender": {"id": igsid},
			"recipient": {"id": account},
			"timestamp": ms(now_datetime()),
			"message": {"mid": mid, "text": text},
		}

	def instagram_read(self, account: str, igsid: str, mid: str) -> dict[str, object]:
		return {
			"sender": {"id": igsid},
			"recipient": {"id": account},
			"timestamp": ms(now_datetime()) + 1000,
			"read": {"mid": mid},
		}

	def test_instagram_dm_lands_on_the_pages_channel_as_an_instagram_lead(self) -> None:
		account = self.link_instagram()
		igsid = new_id()
		self.graph.answers.append(Response(200, {"name": "Grace Hopper", "username": "amazinggrace", "id": igsid}))
		self.processed(self.instagram_payload(account, self.instagram_event(account, igsid, "Price?", "ig_1")))
		self.assertEqual(self.graph.calls[-1][2]["fields"], "name,username")
		conversation = self.require(igsid)
		self.assertEqual((conversation.platform, conversation.participant_name), ("Instagram", "Grace Hopper"))
		lead = str(conversation.reference_name)
		self.assertEqual(frappe.db.get_value(common.LEAD, lead, "source"), common.INSTAGRAM_LEAD_SOURCE)
		(message,) = messages(str(conversation.name))
		self.assertEqual(message["subject"], "Instagram: Grace Hopper")

		# A reply goes out through the Page, to the Instagram-scoped ID.
		self.graph.answers.append(Response(200, {"recipient_id": igsid, "message_id": "ig_reply"}))
		send(str(conversation.name), "It's $40")
		self.assertEqual(self.graph.calls[-1][1], f"https://graph.facebook.com/v27.0/{self.page_id}/messages")
		self.assertEqual(self.last_body()["recipient"], {"id": igsid})

		# Instagram's read receipt names the message read: it and everything sent before it are read.
		self.processed(self.instagram_payload(account, self.instagram_read(account, igsid, "ig_reply")))
		sent = messages(str(conversation.name))[-1]
		self.assertEqual((sent["read_by_recipient"], sent["delivery_status"]), (1, "Read"))
		self.processed(self.instagram_payload(account, self.instagram_read(account, igsid, "ig_never_sent")))
		title = inbound.title(json.dumps(self.instagram_payload(account)))
		self.assertEqual(title, "instagram · Test Page (Messenger, Instagram)")

	def test_instagram_names_from_username_or_the_ids_tail(self) -> None:
		account = self.link_instagram()
		by_username, unnamed = new_id(), new_id()
		self.graph.answers.append(Response(200, {"username": "nwoutdoor", "id": by_username}))
		self.processed(self.instagram_payload(account, self.instagram_event(account, by_username, "hi", "ig_2")))
		self.assertEqual(self.require(by_username).participant_name, "@nwoutdoor")
		self.graph.answers.append(Response(200, {}))
		self.processed(self.instagram_payload(account, self.instagram_event(account, unnamed, "hi", "ig_3")))
		conversation = self.require(unnamed)
		self.assertEqual(conversation.participant_name, f"Instagram contact {unnamed[-4:]}")
		self.assertEqual(frappe.db.get_value(common.LEAD, conversation.reference_name, "first_name"), "Instagram")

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
		self.processed(self.instagram_payload(account, referral))
		conversation = self.require(igsid)
		self.assertEqual((conversation.platform, conversation.origin_ref), ("Instagram", "ig-bio"))
		self.assertEqual(inbound.origin(None, common.INSTAGRAM), None)
		stranger = deliver(self.instagram_payload("42", self.instagram_event("42", new_id(), "hi", "ig_4")))
		self.assertIn(
			"No enabled Meta Channel for Page, Instagram account or WhatsApp number 42",
			cast("str", event_state(stranger)["error"]),
		)
