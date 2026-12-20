# SPDX-License-Identifier: AGPL-3.0-or-later
"""WhatsApp on a real site: the channel and its templates, inbound messages and statuses, replies inside the
24-hour window and templates outside it. Meta's Graph API is the recording fake of tests/test_messenger, answering
with the WhatsApp Cloud API's documented shapes."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, cast
from unittest.mock import MagicMock, patch

import frappe
from conversations import common as inbox
from conversations import inbound as inbox_inbound
from conversations import outbound as inbox_outbound
from conversations.conversations.doctype.conversation.conversation import Conversation
from frappe.tests import IntegrationTestCase
from frappe.utils import now_datetime
from meta_messaging import common, inbound, whatsapp
from meta_messaging.events import MessageEvent, parse_payload
from meta_messaging.graph import Download, GraphClient, Response
from meta_messaging.meta_messaging.doctype.meta_channel.meta_channel import MetaChannel
from meta_messaging.tests import schema, test_messenger

if TYPE_CHECKING:
	from collections.abc import Mapping

	from frappe.database.database import Row

WABA_ID = "102290129340398"
BODY = "Hi {{1}}, your quote is ready."


def seconds(at: datetime) -> str:
	return str(test_messenger.ms(at) // 1000)


def approved(name: str, body: str, language: str = "en_US") -> dict[str, object]:
	return {
		"name": name,
		"language": language,
		"category": "UTILITY",
		"status": "APPROVED",
		"components": [{"type": "BODY", "text": body}],
	}


class TestWhatsApp(IntegrationTestCase):
	@classmethod
	def setUpClass(cls) -> None:
		super().setUpClass()
		test_messenger.configure(common.SETTINGS, enabled=1, fetch_profiles=1)
		test_messenger.configure(inbox.SETTINGS, enabled=1, create_leads=1, download_attachments=1, max_attachment_mb=1)
		test_messenger.make_sales_user(test_messenger.SALES_USER, "Meta Sales")

	def setUp(self) -> None:
		self.graph: test_messenger.Graph = test_messenger.Graph()
		common.set_graph_client(GraphClient(transport=self.graph.transport, downloader=self.graph.downloader))
		self.phone_id: str = test_messenger.new_id()
		self.wa_id: str = test_messenger.new_id()
		self.channel: MetaChannel = self.make_channel(self.phone_id, page_name="Northwind Sales")

	def tearDown(self) -> None:
		common.set_graph_client(None)
		frappe.set_user("Administrator")

	# ------------------------------------------------------------ helpers

	def make_channel(self, phone_id: str, **fields: object) -> MetaChannel:
		doc = frappe.get_doc(
			{
				"doctype": common.CHANNEL,
				"platform": common.WHATSAPP,
				"page_id": phone_id,
				"whatsapp_business_account_id": WABA_ID,
				"access_token": test_messenger.PAGE_TOKEN,
				"lead_owner": "Administrator",
				**fields,
			}
		)
		return cast(MetaChannel, doc.insert(ignore_permissions=True))

	def payload(self, phone_id: str | None = None, **value: object) -> dict[str, object]:
		return {
			"object": "whatsapp_business_account",
			"entry": [
				{
					"id": WABA_ID,
					"changes": [
						{
							"field": "messages",
							"value": {
								"messaging_product": "whatsapp",
								"metadata": {"phone_number_id": phone_id or self.phone_id},
								**value,
							},
						}
					],
				}
			],
		}

	def message(self, wamid: str, at: datetime | None = None, **part: object) -> dict[str, object]:
		return {
			"from": self.wa_id,
			"id": wamid,
			"timestamp": seconds(at or now_datetime()),
			"type": "text",
			"text": {"body": "Do you ship to Calgary?"},
			**part,
		}

	def status(self, wamid: str, status: str, **extra: object) -> dict[str, object]:
		return {
			"id": wamid,
			"recipient_id": self.wa_id,
			"status": status,
			"timestamp": seconds(now_datetime()),
			**extra,
		}

	def deliver(self, payload: dict[str, object]) -> str:
		name = test_messenger.deliver(payload)
		stored = test_messenger.event_state(name)
		self.assertEqual(stored["status"], "Processed", stored["error"])
		return name

	def row(self, doctype: str, filters: str | dict[str, object], *fields: str) -> Row:
		found = frappe.db.get_value(doctype, filters, list(fields), as_dict=True)
		assert found is not None
		return found

	def conversation(self) -> Conversation:
		name = inbox_inbound.find_conversation(common.CHANNEL, str(self.channel.name), self.wa_id)
		self.assertTrue(name)
		return cast(Conversation, frappe.get_doc(inbox.CONVERSATION, str(name)))

	def start(self, minutes_ago: int = 5, name: str = "Kerry Fisher") -> Conversation:
		contacts = [{"profile": {"name": name}, "wa_id": self.wa_id}]
		at = now_datetime() - timedelta(minutes=minutes_ago)
		self.deliver(self.payload(contacts=contacts, messages=[self.message(f"wamid.{test_messenger.new_id()}", at)]))
		return self.conversation()

	def sent(self, wamid: str) -> Response:
		return Response(
			200,
			{"messaging_product": "whatsapp", "contacts": [{"wa_id": self.wa_id}], "messages": [{"id": wamid}]},
		)

	def communication(self, wamid: str, *fields: str) -> Row:
		return self.row(inbox.COMMUNICATION, {inbox.MESSAGE_ID_FIELD: wamid}, *fields)

	def add_template(self, name: str, body: str, count: int, fields: str | None = None) -> str:
		self.channel.append(
			"whatsapp_templates",
			{
				"template_name": name,
				"language": "en_US",
				"parameter_count": count,
				"body": body,
				"parameter_fields": fields,
			},
		)
		self.channel.save(ignore_permissions=True)
		return str(self.channel.whatsapp_templates[-1].name)

	def last_body(self) -> Mapping[str, object]:
		body = self.graph.calls[-1][3]
		assert body is not None
		return body

	# ------------------------------------------------------------ channel

	def test_whatsapp_channel_title_and_checks(self) -> None:
		self.assertEqual(self.channel.title, "Northwind Sales (WhatsApp)")
		unnamed = self.make_channel(test_messenger.new_id())
		self.assertEqual(unnamed.title, f"Number {unnamed.page_id[-4:]} (WhatsApp)")
		with self.assertRaisesRegex(frappe.ValidationError, "not the phone number"):
			self.make_channel("+1 780 555 0100")
		with self.assertRaisesRegex(frappe.ValidationError, "WhatsApp Business Account ID must be"):
			self.make_channel(test_messenger.new_id(), whatsapp_business_account_id="northwind")
		with self.assertRaisesRegex(frappe.ValidationError, "no Facebook Page or Instagram account"):
			self.make_channel(test_messenger.new_id(), instagram_account_id=test_messenger.new_id())
		messenger = cast(
			MetaChannel,
			frappe.get_doc(
				{"doctype": common.CHANNEL, "page_id": test_messenger.new_id(), "whatsapp_business_account_id": WABA_ID}
			),
		)
		with self.assertRaisesRegex(frappe.ValidationError, "Only a WhatsApp channel"):
			messenger.validate()

	def test_template_parameter_fields_are_checked(self) -> None:
		self.add_template("no_params", "Hello", 0)
		self.add_template("unmapped", BODY, 1)
		self.add_template("greeting", BODY, 1, "first_name")
		with self.assertRaisesRegex(frappe.ValidationError, "takes 1 parameters; Parameter Fields names 2"):
			self.add_template("two", BODY, 1, "first_name, last_name")
		self.channel.reload()
		with self.assertRaisesRegex(frappe.ValidationError, "shoe_size is not a CRM Lead or Deal field"):
			self.add_template("odd", BODY, 1, "shoe_size")

	def test_sync_keeps_mappings_and_drops_what_cannot_be_sent(self) -> None:
		self.add_template("greeting", BODY, 1, "first_name")
		self.add_template("reminder", "See you {{1}}", 1, "first_name")
		self.graph.answers.append(
			Response(
				200,
				{
					"data": [
						approved("greeting", BODY),
						approved("reminder", "See you {{1}} at {{2}}"),
						approved("hello_world", "Hello"),
						{**approved("pending", "x"), "status": "PENDING"},
					]
				},
			)
		)
		self.assertEqual(cast(MetaChannel, frappe.get_doc(common.CHANNEL, str(self.channel.name))).sync_templates(), 3)
		self.assertEqual(self.graph.calls[-1][1], f"https://graph.facebook.com/v27.0/{WABA_ID}/message_templates")
		self.channel.reload()
		rows = {t.template_name: (t.parameter_count, t.parameter_fields) for t in self.channel.whatsapp_templates}
		self.assertEqual(rows, {"greeting": (1, "first_name"), "reminder": (2, None), "hello_world": (0, None)})

	def test_sync_refusals(self) -> None:
		messenger = frappe.get_doc(
			{"doctype": common.CHANNEL, "page_id": test_messenger.new_id(), "access_token": test_messenger.PAGE_TOKEN}
		).insert(ignore_permissions=True)
		with self.assertRaisesRegex(frappe.ValidationError, "Only a WhatsApp channel has message templates"):
			whatsapp.sync_templates(str(messenger.name))
		self.graph.answers.append(Response(400, {"error": {"message": "Invalid WABA", "code": 100}}))
		with self.assertRaisesRegex(frappe.ValidationError, "WhatsApp refused the template list: Invalid WABA"):
			whatsapp.sync_templates(str(self.channel.name))
		frappe.set_user(test_messenger.SALES_USER)
		with self.assertRaises(frappe.PermissionError):
			cast(MetaChannel, frappe.get_doc(common.CHANNEL, str(self.channel.name))).sync_templates()

	def test_daily_sync_logs_a_failing_channel_and_goes_on(self) -> None:
		def sync(name: str) -> int:
			if name == self.channel.name:
				raise RuntimeError("token expired")
			return 0

		other = self.make_channel(test_messenger.new_id())
		commit, rollback = MagicMock(), MagicMock()
		with (
			patch.object(whatsapp, "sync_templates", side_effect=sync) as synced,
			patch.object(frappe.db, "commit", commit),
			patch.object(frappe.db, "rollback", rollback),
		):
			whatsapp.sync_all_templates()
		names = [call.args[0] for call in synced.call_args_list]
		self.assertIn(self.channel.name, names)
		self.assertIn(other.name, names)
		rollback.assert_called()
		commit.assert_called()
		title = f"Meta Messaging: WhatsApp templates of {self.channel.name} not synced"
		self.assertTrue(frappe.db.exists("Error Log", {"method": title}))

	# ------------------------------------------------------------ inbound

	def test_message_makes_a_whatsapp_lead_named_from_the_payload(self) -> None:
		conversation = self.start()
		self.assertEqual((conversation.platform, conversation.participant_name), ("WhatsApp", "Kerry Fisher"))
		lead = str(conversation.reference_name)
		values = self.row(common.LEAD, lead, "mobile_no", "source", "first_name")
		self.assertEqual((values.mobile_no, values.source, values.first_name), (f"+{self.wa_id}", "WhatsApp", "Kerry"))
		(message,) = test_messenger.messages(str(conversation.name))
		self.assertEqual(message["subject"], "WhatsApp: Kerry Fisher")
		self.assertIn("Do you ship to Calgary?", cast("str", message["content"]))
		# No profile lookup: the fake would have failed an unexpected call.
		self.assertEqual(self.graph.calls, [])
		title = frappe.get_all(inbox.INBOUND_EVENT, order_by="creation desc", limit=1, pluck="title")[0]
		self.assertIn("Northwind Sales (WhatsApp)", str(title))

	def test_unnamed_sender_and_ad_referral(self) -> None:
		referral = {"source_type": "ad", "source_id": "120208", "source_url": "https://fb.me/x"}
		payload = self.payload(messages=[self.message("wamid.ad", referral=referral)])
		self.deliver(payload)
		conversation = self.conversation()
		self.assertEqual(conversation.participant_name, f"WhatsApp contact {self.wa_id[-4:]}")
		self.assertEqual(conversation.origin_ad_id, "120208")
		(parsed,) = parse_payload(payload)
		assert isinstance(parsed, MessageEvent)
		message = inbound.message(str(self.channel.name), common.WHATSAPP, parsed)
		with patch.object(inbox_inbound, "lead_has_field", return_value=True):
			origin = inbox_inbound.lead_origin(conversation, message)
		self.assertEqual(
			(origin["cmc_form"], origin["cmc_utm_campaign"], origin["cmc_utm_source"], origin["cmc_utm_medium"]),
			("Northwind Sales (WhatsApp)", "ad 120208", "facebook", "whatsapp"),
		)

	def test_media_is_fetched_by_id_with_the_token(self) -> None:
		url = "https://lookaside.fbsbx.com/whatsapp_business/attachments/?mid=1"
		self.graph.answers.append(Response(200, {"url": url, "mime_type": "image/jpeg", "id": "media-1"}))
		self.graph.files[url] = Download(base64.b64decode(test_messenger.TINY_JPEG), "image/jpeg")
		image = self.message("wamid.img", type="image", image={"id": "media-1", "caption": "this part"})
		self.deliver(self.payload(messages=[image]))
		self.assertTrue(self.graph.calls[-1][1].endswith("/media-1"))
		self.assertEqual(self.graph.download_headers, [{"Authorization": f"Bearer {test_messenger.PAGE_TOKEN}"}])
		communication = self.communication("wamid.img", "name", "content")
		self.assertIn("this part", cast("str", communication.content))
		attached = {"attached_to_doctype": inbox.COMMUNICATION, "attached_to_name": communication.name}
		self.assertTrue(frappe.db.exists("File", attached))

	def test_statuses_mark_read_and_failed_and_ignore_the_rest(self) -> None:
		conversation = self.start()
		for wamid in ("wamid.read", "wamid.failed", "wamid.delivered"):
			self.graph.answers.append(self.sent(wamid))
			test_messenger.send(str(conversation.name), f"about {wamid}")
		other_phone = test_messenger.new_id()
		self.make_channel(other_phone)
		statuses = [
			self.status("wamid.read", "read"),
			self.status("wamid.failed", "failed", errors=[{"code": 131047, "title": "Re-engagement message"}]),
			self.status("wamid.delivered", "delivered"),
			self.status("wamid.never_ours", "read"),
		]
		self.deliver(self.payload(statuses=statuses))
		# The same wamid named by another number's webhook is not this channel's message.
		self.deliver(self.payload(other_phone, statuses=[self.status("wamid.delivered", "read")]))
		read = self.communication("wamid.read", "read_by_recipient", "delivery_status")
		self.assertEqual((read.read_by_recipient, read.delivery_status), (1, "Read"))
		self.assertEqual(self.communication("wamid.failed", "delivery_status").delivery_status, "Error")
		delivered = self.communication("wamid.delivered", "read_by_recipient", "delivery_status")
		self.assertEqual((delivered.read_by_recipient, delivered.delivery_status), (0, "Sent"))
		self.assertTrue(frappe.db.exists("Error Log", {"method": "Conversations: message not delivered"}))

	# ------------------------------------------------------------ outbound

	def test_reply_inside_the_window_is_free_text(self) -> None:
		conversation = self.start()
		(thread,) = inbox_outbound.get_threads(common.LEAD, str(conversation.reference_name))
		self.assertEqual((thread["platform"], thread["can_reply"], thread["extras"]), ("WhatsApp", True, []))
		self.graph.answers.append(self.sent("wamid.reply"))
		test_messenger.send(str(conversation.name), "Yes, we do.")
		self.assertEqual(self.graph.calls[-1][1], f"https://graph.facebook.com/v27.0/{self.phone_id}/messages")
		self.assertEqual(
			self.last_body(),
			{
				"messaging_product": "whatsapp",
				"recipient_type": "individual",
				"to": self.wa_id,
				"type": "text",
				"text": {"body": "Yes, we do."},
			},
		)
		sent = self.communication("wamid.reply", "subject", "delivery_status")
		self.assertEqual((sent.subject, sent.delivery_status), ("WhatsApp: Kerry Fisher", "Sent"))

	def test_outside_the_window_only_a_template_goes(self) -> None:
		greeting = self.add_template("greeting", BODY, 1, "first_name")
		conversation = self.start(minutes_ago=2 * 24 * 60)
		lead = str(conversation.reference_name)
		(thread,) = inbox_outbound.get_threads(common.LEAD, lead)
		self.assertFalse(thread["can_reply"])
		(extra,) = thread["extras"]
		self.assertEqual(extra["fieldname"], "template")
		options = cast("list[dict[str, str]]", extra["options"])
		self.assertEqual([o["label"] for o in options], ["greeting (en_US)"])
		self.assertIn("The 24-hour window is closed: send an approved WhatsApp template.", thread["html"])
		with self.assertRaisesRegex(frappe.ValidationError, "The 24-hour window is closed: send an approved WhatsApp"):
			test_messenger.send(str(conversation.name), "free text")
		self.graph.answers.append(self.sent("wamid.template"))
		test_messenger.send(str(conversation.name), template=greeting)
		self.assertEqual(
			self.last_body()["template"],
			{
				"name": "greeting",
				"language": {"code": "en_US"},
				"components": [{"type": "body", "parameters": [{"type": "text", "text": "Kerry"}]}],
			},
		)
		self.assertIn(
			"Hi Kerry, your quote is ready.", cast("str", self.communication("wamid.template", "content").content)
		)

	def test_template_parameters_come_from_the_lead_or_are_refused(self) -> None:
		unmapped = self.add_template("unmapped", BODY, 1)
		deal_only = self.add_template("deal_only", BODY, 1, "deal_owner")
		empty = self.add_template("empty", BODY, 1, "organization")
		bare = self.add_template("hello_world", "", 0)
		conversation = self.start()
		name = str(conversation.name)
		for template, message in (
			(unmapped, "takes 1 parameters: name the lead or deal fields"),
			(deal_only, "uses deal_owner, which a CRM Lead doesn't have"),
			(empty, "needs Organization, which is empty"),
			("not-a-row", "isn't one of this channel's approved WhatsApp templates"),
		):
			with self.assertRaisesRegex(frappe.ValidationError, message):
				test_messenger.send(name, template=template)
		self.graph.answers.append(self.sent("wamid.bare"))
		test_messenger.send(name, template=bare)
		self.assertEqual(self.communication("wamid.bare", "content").content, "<p>hello_world</p>")

	def test_whatsapp_refusals_are_reported(self) -> None:
		bare = self.add_template("hello_world", "Hello", 0)
		conversation = self.start()
		refusal = Response(400, {"error": {"message": "Recipient not on WhatsApp", "code": 131026}})
		self.graph.answers.append(refusal)
		with self.assertRaisesRegex(frappe.ValidationError, "WhatsApp refused the message: Recipient not on WhatsApp"):
			test_messenger.send(str(conversation.name), "hi")
		self.graph.answers.append(refusal)
		with self.assertRaisesRegex(frappe.ValidationError, "WhatsApp refused the message"):
			test_messenger.send(str(conversation.name), template=bare)

	def test_window_closed_without_templates(self) -> None:
		conversation = self.start(minutes_ago=2 * 24 * 60)
		(thread,) = inbox_outbound.get_threads(common.LEAD, str(conversation.reference_name))
		self.assertEqual((thread["can_reply"], thread["extras"]), (False, []))
		self.assertIn("The 24-hour reply window is closed", thread["html"])


class TestMetaWhatsAppTemplateSchema(schema.SchemaCase):
	DOCTYPE = "Meta WhatsApp Template"
