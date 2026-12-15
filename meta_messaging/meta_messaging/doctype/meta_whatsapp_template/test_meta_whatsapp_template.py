# SPDX-License-Identifier: AGPL-3.0-or-later
"""WhatsApp on a real site: the channel and its templates, inbound messages and statuses, replies inside the
24-hour window and templates outside it. Meta's Graph API is the recording fake of test_meta_conversation, answering
with the WhatsApp Cloud API's documented shapes."""

from __future__ import annotations

import base64
import json
from datetime import datetime, timedelta
from typing import Any, cast
from unittest.mock import MagicMock, patch

import frappe
from frappe.core.doctype.user.user import User
from frappe.tests import IntegrationTestCase
from frappe.utils import now_datetime
from meta_messaging import common, inbound, install, outbound, whatsapp
from meta_messaging.graph import Download, GraphClient, Response
from meta_messaging.meta_messaging.doctype.meta_channel.meta_channel import MetaChannel
from meta_messaging.meta_messaging.doctype.meta_conversation import test_meta_conversation as base
from meta_messaging.meta_messaging.doctype.meta_conversation.meta_conversation import MetaConversation
from meta_messaging.tests import schema

WABA_ID = "102290129340398"
BODY = "Hi {{1}}, your quote is ready."


def seconds(at: datetime) -> str:
	return str(base.ms(at) // 1000)


def approved(name: str, body: str, language: str = "en_US") -> dict[str, Any]:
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
		install.ensure()
		settings = frappe.get_single(common.SETTINGS)
		settings.update(
			{"enabled": 1, "create_leads": 1, "fetch_profiles": 1, "download_attachments": 1, "max_attachment_mb": 1}
		)
		settings.save(ignore_permissions=True)
		user = frappe.get_doc(
			{"doctype": "User", "email": base.SALES_USER, "first_name": "Meta Sales", "send_welcome_email": 0}
		).insert(ignore_permissions=True, ignore_if_duplicate=True)
		cast(User, user).add_roles("Sales User")

	def setUp(self) -> None:
		self.graph = base.Graph()
		common.set_graph_client(GraphClient(transport=self.graph.transport, downloader=self.graph.downloader))
		self.phone_id = base.new_id()
		self.wa_id = base.new_id()
		self.channel = self.make_channel(self.phone_id, page_name="Northwind Sales")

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
				"access_token": base.PAGE_TOKEN,
				"lead_owner": "Administrator",
				**fields,
			}
		)
		return cast(MetaChannel, doc.insert(ignore_permissions=True))

	def payload(self, phone_id: str | None = None, **value: object) -> dict[str, Any]:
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

	def message(self, wamid: str, at: datetime | None = None, **part: object) -> dict[str, Any]:
		return {
			"from": self.wa_id,
			"id": wamid,
			"timestamp": seconds(at or now_datetime()),
			"type": "text",
			"text": {"body": "Do you ship to Calgary?"},
			**part,
		}

	def status(self, wamid: str, status: str, **extra: object) -> dict[str, Any]:
		return {
			"id": wamid,
			"recipient_id": self.wa_id,
			"status": status,
			"timestamp": seconds(now_datetime()),
			**extra,
		}

	def deliver(self, payload: dict[str, Any]) -> str:
		event = frappe.get_doc({"doctype": common.WEBHOOK_EVENT, "payload": json.dumps(payload)}).insert(
			ignore_permissions=True
		)
		name = str(event.name)
		inbound.process_event(name)
		stored = self.row(common.WEBHOOK_EVENT, name, "status", "error")
		self.assertEqual(stored.status, "Processed", stored.error)
		return name

	def row(self, doctype: str, filters: object, *fields: str) -> Any:
		found = frappe.db.get_value(doctype, filters, list(fields), as_dict=True)
		assert found is not None
		return found

	def conversation(self) -> MetaConversation:
		name = frappe.db.get_value(common.CONVERSATION, {"channel": self.channel.name, "participant_id": self.wa_id})
		self.assertTrue(name)
		return cast(MetaConversation, frappe.get_doc(common.CONVERSATION, str(name)))

	def start(self, minutes_ago: int = 5, name: str = "Kerry Fisher") -> MetaConversation:
		contacts = [{"profile": {"name": name}, "wa_id": self.wa_id}]
		at = now_datetime() - timedelta(minutes=minutes_ago)
		self.deliver(self.payload(contacts=contacts, messages=[self.message(f"wamid.{base.new_id()}", at)]))
		return self.conversation()

	def sent(self, wamid: str) -> Response:
		return Response(
			200,
			{"messaging_product": "whatsapp", "contacts": [{"wa_id": self.wa_id}], "messages": [{"id": wamid}]},
		)

	def communication(self, wamid: str, *fields: str) -> Any:
		return self.row(common.COMMUNICATION, {"meta_message_id": wamid}, *fields)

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

	def last_body(self) -> Any:
		body = self.graph.calls[-1][3]
		assert body is not None
		return body

	# ------------------------------------------------------------ channel

	def test_whatsapp_channel_title_and_checks(self) -> None:
		self.assertEqual(self.channel.title, "Northwind Sales (WhatsApp)")
		unnamed = self.make_channel(base.new_id())
		self.assertEqual(unnamed.title, f"Number {unnamed.page_id[-4:]} (WhatsApp)")
		with self.assertRaisesRegex(frappe.ValidationError, "not the phone number"):
			self.make_channel("+1 780 555 0100")
		with self.assertRaisesRegex(frappe.ValidationError, "WhatsApp Business Account ID must be"):
			self.make_channel(base.new_id(), whatsapp_business_account_id="northwind")
		with self.assertRaisesRegex(frappe.ValidationError, "no Facebook Page or Instagram account"):
			self.make_channel(base.new_id(), instagram_account_id=base.new_id())
		messenger = frappe.get_doc(
			{"doctype": common.CHANNEL, "page_id": base.new_id(), "whatsapp_business_account_id": WABA_ID}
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
			{"doctype": common.CHANNEL, "page_id": base.new_id(), "access_token": base.PAGE_TOKEN}
		).insert(ignore_permissions=True)
		with self.assertRaisesRegex(frappe.ValidationError, "Only a WhatsApp channel has message templates"):
			whatsapp.sync_templates(str(messenger.name))
		self.graph.answers.append(Response(400, {"error": {"message": "Invalid WABA", "code": 100}}))
		with self.assertRaisesRegex(frappe.ValidationError, "WhatsApp refused the template list: Invalid WABA"):
			whatsapp.sync_templates(str(self.channel.name))
		frappe.set_user(base.SALES_USER)
		with self.assertRaises(frappe.PermissionError):
			cast(MetaChannel, frappe.get_doc(common.CHANNEL, str(self.channel.name))).sync_templates()

	def test_daily_sync_logs_a_failing_channel_and_goes_on(self) -> None:
		def sync(name: str) -> int:
			if name == self.channel.name:
				raise RuntimeError("token expired")
			return 0

		other = self.make_channel(base.new_id())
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
		(message,) = frappe.get_all(
			common.COMMUNICATION, filters={"meta_conversation": conversation.name}, fields=["subject", "content"]
		)
		self.assertEqual(message.subject, "WhatsApp: Kerry Fisher")
		self.assertIn("Do you ship to Calgary?", str(message.content))
		# No profile lookup: the fake would have failed an unexpected call.
		self.assertEqual(self.graph.calls, [])
		title = frappe.get_all(common.WEBHOOK_EVENT, order_by="creation desc", limit=1, pluck="title")[0]
		self.assertIn("Northwind Sales (WhatsApp)", str(title))

	def test_unnamed_sender_and_ad_referral(self) -> None:
		referral = {"source_type": "ad", "source_id": "120208", "source_url": "https://fb.me/x"}
		self.deliver(self.payload(messages=[self.message("wamid.ad", referral=referral)]))
		conversation = self.conversation()
		self.assertEqual(conversation.participant_name, f"WhatsApp contact {self.wa_id[-4:]}")
		self.assertEqual(conversation.referral_ad_id, "120208")
		with patch.object(inbound, "lead_has_field", return_value=True):
			origin = inbound.lead_origin(conversation)
		self.assertEqual(
			(origin["cmc_form"], origin["cmc_utm_campaign"], origin["cmc_utm_source"], origin["cmc_utm_medium"]),
			("WhatsApp: Northwind Sales", "ad 120208", "facebook", "whatsapp"),
		)
		self.assertEqual(inbound.lead_source(None, common.WHATSAPP), common.WHATSAPP_LEAD_SOURCE)

	def test_media_is_fetched_by_id_with_the_token(self) -> None:
		url = "https://lookaside.fbsbx.com/whatsapp_business/attachments/?mid=1"
		self.graph.answers.append(Response(200, {"url": url, "mime_type": "image/jpeg", "id": "media-1"}))
		self.graph.files[url] = Download(base64.b64decode(base.TINY_JPEG), "image/jpeg")
		image = self.message("wamid.img", type="image", image={"id": "media-1", "caption": "this part"})
		self.deliver(self.payload(messages=[image]))
		self.assertTrue(self.graph.calls[-1][1].endswith("/media-1"))
		self.assertEqual(self.graph.download_headers, [{"Authorization": f"Bearer {base.PAGE_TOKEN}"}])
		communication = self.communication("wamid.img", "name", "content")
		self.assertIn("this part", communication.content)
		attached = {"attached_to_doctype": common.COMMUNICATION, "attached_to_name": communication.name}
		self.assertTrue(frappe.db.exists("File", attached))

	def test_statuses_mark_read_and_failed_and_ignore_the_rest(self) -> None:
		conversation = self.start()
		for wamid in ("wamid.read", "wamid.failed", "wamid.delivered"):
			self.graph.answers.append(self.sent(wamid))
			outbound.send_message(str(conversation.name), f"about {wamid}")
		other_phone = base.new_id()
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
		self.assertTrue(frappe.db.exists("Error Log", {"method": "Meta Messaging: WhatsApp message not delivered"}))

	# ------------------------------------------------------------ outbound

	def test_reply_inside_the_window_is_free_text(self) -> None:
		conversation = self.start()
		(thread,) = outbound.get_threads(common.LEAD, str(conversation.reference_name))
		self.assertEqual((thread["platform"], thread["can_reply"], thread["templates"]), ("WhatsApp", True, []))
		self.graph.answers.append(self.sent("wamid.reply"))
		outbound.send_message(str(conversation.name), "Yes, we do.")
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
		(thread,) = outbound.get_threads(common.LEAD, lead)
		self.assertFalse(thread["can_reply"])
		self.assertEqual([t["template_name"] for t in thread["templates"]], ["greeting"])
		self.assertIn("only an approved WhatsApp template can be sent", thread["html"])
		with self.assertRaisesRegex(frappe.ValidationError, "send Kerry Fisher an approved WhatsApp template instead"):
			outbound.send_message(str(conversation.name), "free text")
		self.graph.answers.append(self.sent("wamid.template"))
		outbound.send_message(str(conversation.name), template=greeting)
		self.assertEqual(
			self.last_body()["template"],
			{
				"name": "greeting",
				"language": {"code": "en_US"},
				"components": [{"type": "body", "parameters": [{"type": "text", "text": "Kerry"}]}],
			},
		)
		self.assertIn("Hi Kerry, your quote is ready.", self.communication("wamid.template", "content").content)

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
				outbound.send_message(name, template=template)
		self.graph.answers.append(self.sent("wamid.bare"))
		outbound.send_message(name, template=bare)
		self.assertEqual(self.communication("wamid.bare", "content").content, "<p>hello_world</p>")

	def test_whatsapp_refusals_are_reported(self) -> None:
		bare = self.add_template("hello_world", "Hello", 0)
		conversation = self.start()
		refusal = Response(400, {"error": {"message": "Recipient not on WhatsApp", "code": 131026}})
		self.graph.answers.append(refusal)
		with self.assertRaisesRegex(frappe.ValidationError, "WhatsApp refused the message: Recipient not on WhatsApp"):
			outbound.send_message(str(conversation.name), "hi")
		self.graph.answers.append(refusal)
		with self.assertRaisesRegex(frappe.ValidationError, "WhatsApp refused the message"):
			outbound.send_message(str(conversation.name), template=bare)

	def test_a_template_is_refused_on_messenger(self) -> None:
		messenger = frappe.get_doc(
			{"doctype": common.CHANNEL, "page_id": base.new_id(), "access_token": base.PAGE_TOKEN}
		).insert(ignore_permissions=True)
		conversation = frappe.get_doc(
			{
				"doctype": common.CONVERSATION,
				"channel": messenger.name,
				"participant_id": base.new_id(),
				"reference_doctype": common.LEAD,
				"reference_name": self.start().reference_name,
				"last_inbound_at": now_datetime(),
			}
		)
		conversation.flags.ignore_permissions = True
		conversation.insert()
		with self.assertRaisesRegex(frappe.ValidationError, "Templates are WhatsApp's"):
			outbound.send_message(str(conversation.name), template="any")


class TestMetaWhatsAppTemplateSchema(schema.SchemaCase):
	DOCTYPE = "Meta WhatsApp Template"
