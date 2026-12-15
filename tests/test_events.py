# SPDX-License-Identifier: AGPL-3.0-or-later
"""Payload shapes follow Meta's Messenger webhook reference (messages, message_echoes,
message_deliveries, message_reads)."""

from typing import Any

import pytest

from meta_messaging.events import (
	Attachment,
	DeliveryEvent,
	MessageEvent,
	PayloadError,
	ReadEvent,
	Referral,
	ReferralEvent,
	StatusEvent,
	UnhandledEvent,
	parse_payload,
	summary,
)

PAGE = "106708345432"
PSID = "2209438295823758"


def envelope(*events: object, key: str = "messaging", page: str = PAGE) -> dict[str, Any]:
	return {"object": "page", "entry": [{"id": page, "time": 1458692752478, key: list(events)}]}


def test_text_message() -> None:
	(event,) = parse_payload(
		envelope(
			{
				"sender": {"id": PSID},
				"recipient": {"id": PAGE},
				"timestamp": 1458692752478,
				"message": {"mid": "m_1457764197618:41d102a3e1ae206a38", "text": "hello, world!"},
			}
		)
	)
	assert event == MessageEvent(
		page_id=PAGE,
		psid=PSID,
		timestamp_ms=1458692752478,
		mid="m_1457764197618:41d102a3e1ae206a38",
		is_echo=False,
		text="hello, world!",
	)


def test_message_with_attachments_reply_and_quick_reply() -> None:
	(event,) = parse_payload(
		envelope(
			{
				"sender": {"id": PSID},
				"recipient": {"id": PAGE},
				"timestamp": 1,
				"message": {
					"mid": "m_2",
					"attachments": [
						{"type": "image", "payload": {"url": "https://scontent.example/img.jpg"}},
						{
							"type": "sticker",
							"payload": {"url": "https://scontent.example/s.png", "sticker_id": 369239263222822},
						},
					],
					"reply_to": {"mid": "m_1", "is_self_reply": False},
					"quick_reply": {"payload": "PRICING"},
				},
			}
		)
	)
	assert event.attachments == (
		Attachment(type="image", url="https://scontent.example/img.jpg"),
		Attachment(type="sticker", url="https://scontent.example/s.png", sticker_id="369239263222822"),
	)
	assert event.reply_to_mid == "m_1"
	assert event.quick_reply_payload == "PRICING"
	assert event.text is None


def test_echo_reverses_sender_and_recipient() -> None:
	(event,) = parse_payload(
		envelope(
			{
				"sender": {"id": PAGE},
				"recipient": {"id": PSID},
				"timestamp": 5,
				"message": {"is_echo": True, "app_id": 26390203743090, "mid": "m_echo", "text": "from the inbox"},
			}
		)
	)
	assert isinstance(event, MessageEvent)
	assert event.is_echo
	assert event.psid == PSID
	assert event.app_id == "26390203743090"


def test_delivery_with_and_without_mids() -> None:
	with_mids, without = parse_payload(
		envelope(
			{
				"sender": {"id": PSID},
				"recipient": {"id": PAGE},
				"timestamp": 10,
				"delivery": {"mids": ["mid.1458668856218:ed81099e15d3f4f233"], "watermark": 1458668856253},
			},
			{
				"sender": {"id": PSID},
				"recipient": {"id": PAGE},
				"timestamp": 11,
				"delivery": {"watermark": 1458668856254},
			},
		)
	)
	assert with_mids == DeliveryEvent(PAGE, PSID, 10, 1458668856253, ("mid.1458668856218:ed81099e15d3f4f233",))
	assert without == DeliveryEvent(PAGE, PSID, 11, 1458668856254, ())


def test_read() -> None:
	(event,) = parse_payload(
		envelope(
			{
				"sender": {"id": PSID},
				"recipient": {"id": PAGE},
				"timestamp": 1458668856463,
				"read": {"watermark": 1458668856253},
			}
		)
	)
	assert event == ReadEvent(PAGE, PSID, 1458668856463, 1458668856253)


def test_instagram_message_and_read_by_mid() -> None:
	payload = {
		"object": "instagram",
		"entry": [
			{
				"id": "17841400000000000",
				"time": 1,
				"messaging": [
					{
						"sender": {"id": "IGSID1"},
						"recipient": {"id": "17841400000000000"},
						"timestamp": 1,
						"message": {"mid": "ig_m1", "text": "hi from the gram"},
					},
					{
						"sender": {"id": "IGSID1"},
						"recipient": {"id": "17841400000000000"},
						"timestamp": 2,
						"read": {"mid": "ig_m0"},
					},
				],
			}
		],
	}
	message, read = parse_payload(payload)
	assert isinstance(message, MessageEvent)
	assert (message.page_id, message.psid, message.text) == ("17841400000000000", "IGSID1", "hi from the gram")
	assert read == ReadEvent(page_id="17841400000000000", psid="IGSID1", timestamp_ms=2, mid="ig_m0")


def test_other_events_are_unhandled_not_dropped() -> None:
	(event,) = parse_payload(
		envelope(
			{"sender": {"id": PSID}, "recipient": {"id": PAGE}, "timestamp": 3, "postback": {"payload": "GET_STARTED"}}
		)
	)
	assert event == UnhandledEvent(PAGE, 3, ("postback",))


AD_REFERRAL = {
	"ref": "spring-promo",
	"ad_id": 6045246247433,
	"source": "ADS",
	"type": "OPEN_THREAD",
	"ads_context_data": {"ad_title": "Spring", "post_id": "1"},
}


def test_message_from_an_ad_carries_its_referral() -> None:
	(event,) = parse_payload(
		envelope(
			{
				"sender": {"id": PSID},
				"recipient": {"id": PAGE},
				"timestamp": 4,
				"message": {"mid": "m_4", "text": "Is this still on?", "referral": AD_REFERRAL},
			}
		)
	)
	assert event.referral == Referral(source="ADS", ref="spring-promo", ad_id="6045246247433")


def test_referral_and_get_started_referral_are_referral_events() -> None:
	link = {"sender": {"id": PSID}, "recipient": {"id": PAGE}, "timestamp": 5, "referral": {"source": "SHORTLINK"}}
	get_started = {
		"sender": {"id": PSID},
		"recipient": {"id": PAGE},
		"timestamp": 6,
		"postback": {"title": "Get Started", "payload": "GET_STARTED", "referral": {"ref": "qr", "ad_id": ""}},
	}
	assert parse_payload(envelope(link, get_started)) == [
		ReferralEvent(PAGE, PSID, 5, Referral(source="SHORTLINK")),
		ReferralEvent(PAGE, PSID, 6, Referral(ref="qr")),
	]


def test_referral_without_a_psid_is_unhandled() -> None:
	(event,) = parse_payload(
		envelope({"sender": {"user_ref": "u"}, "recipient": {"id": PAGE}, "timestamp": 7, "referral": {"ref": "x"}})
	)
	assert event == UnhandledEvent(PAGE, 7, ("referral",))


def test_summary_names_object_pages_and_kinds() -> None:
	payload = {
		"object": "page",
		"entry": [
			{"id": PAGE, "messaging": [{"sender": {"id": PSID}, "timestamp": 1, "read": {"watermark": 1}}, "x"]},
			{"id": int(PAGE), "standby": [{"sender": {"id": PSID}, "timestamp": 2, "message": {"mid": "m"}}]},
			{"id": "2", "messaging": "x"},
			"x",
		],
	}
	assert summary(payload) == ("page", (PAGE, "2"), ("message", "read"))


def test_summary_of_anything_else_is_empty() -> None:
	assert summary(None) == ("", (), ())
	assert summary({"entry": "x"}) == ("", (), ())


def test_standby_is_unhandled() -> None:
	(event,) = parse_payload(
		envelope(
			{"sender": {"id": PSID}, "recipient": {"id": PAGE}, "timestamp": 4, "message": {"mid": "m", "text": "x"}},
			key="standby",
		)
	)
	assert event == UnhandledEvent(PAGE, 4, ("standby",))


def test_events_sorted_oldest_first_across_entries() -> None:
	payload = {
		"object": "page",
		"entry": [
			{
				"id": PAGE,
				"messaging": [
					{"sender": {"id": PSID}, "recipient": {"id": PAGE}, "timestamp": 20, "message": {"mid": "b"}}
				],
			},
			{
				"id": PAGE,
				"messaging": [
					{"sender": {"id": PSID}, "recipient": {"id": PAGE}, "timestamp": 10, "message": {"mid": "a"}}
				],
			},
		],
	}
	assert [e.mid for e in parse_payload(payload)] == ["a", "b"]


@pytest.mark.parametrize(
	("payload", "message"),
	[
		({"object": "whatsapp_business_account", "entry": []}, "payload.object"),
		({"entry": []}, "missing 'object'"),
		({"object": "page"}, "missing 'entry'"),
		({"object": "page", "entry": [{"messaging": []}]}, "entry[0]: missing 'id'"),
		(envelope({"sender": {"id": PSID}, "recipient": {"id": PAGE}, "message": {"mid": "m"}}), "missing 'timestamp'"),
		(
			envelope({"sender": {"id": PSID}, "recipient": {"id": PAGE}, "timestamp": 1, "message": {"text": "x"}}),
			"missing 'mid'",
		),
		(envelope({"recipient": {"id": PAGE}, "timestamp": 1, "message": {"mid": "m"}}), "missing 'sender'"),
		(envelope({"sender": {"id": PSID}, "timestamp": 1, "delivery": {"mids": []}}), "missing 'watermark'"),
		(
			envelope({"sender": {"id": PSID}, "timestamp": 1, "delivery": {"mids": "m", "watermark": 1}}),
			"mids: not a list",
		),
		(envelope({"sender": {"id": PSID}, "timestamp": True, "read": {"watermark": 1}}), "timestamp: not a number"),
		(envelope({"sender": {"id": ""}, "timestamp": 1, "read": {"watermark": 1}}), "sender.id: not an id"),
		(envelope({"sender": {"id": PSID}, "timestamp": 1, "read": {}}), "missing 'watermark'"),
		(envelope({"sender": {"id": ""}, "timestamp": 1, "read": {"mid": "m"}}), "sender.id: not an id"),
		(
			envelope({"sender": {"id": PSID}, "timestamp": 1, "message": {"mid": "m", "attachments": "x"}}),
			"attachments: not a list",
		),
		(
			envelope(
				{
					"sender": {"id": PSID},
					"timestamp": 1,
					"message": {"mid": "m", "attachments": [{"type": "image", "payload": "x"}]},
				}
			),
			"payload: not an object",
		),
		(envelope({"sender": {"id": PSID}, "timestamp": 1, "message": "x"}), "message: not an object"),
		(
			envelope({"sender": {"id": PSID}, "timestamp": 1, "message": {"mid": "m", "referral": "x"}}),
			"message.referral: not an object",
		),
		(envelope({"sender": {"id": PSID}, "timestamp": 1, "referral": []}), "messaging[0].referral: not an object"),
		(
			envelope({"sender": {"id": PSID}, "timestamp": 1, "postback": {"referral": 1}}),
			"postback.referral: not an object",
		),
		(envelope("x"), "messaging[0]: not an object"),
		({"object": "page", "entry": {}}, "payload.entry: not a list"),
		({"object": "page", "entry": [{"id": PAGE, "messaging": "x"}]}, "messaging: not a list"),
	],
)
def test_malformed_payloads_fail_loudly(payload: object, message: str) -> None:
	with pytest.raises(PayloadError, match=message.replace("[", r"\[").replace("]", r"\]")):
		parse_payload(payload)


# WhatsApp Cloud API (webhooks reference: messages and statuses)

PHONE_ID = "106540352242922"
WA_ID = "16505551234"


def whatsapp(*changes: object) -> dict[str, Any]:
	return {"object": "whatsapp_business_account", "entry": [{"id": "102290129340398", "changes": list(changes)}]}


def messages_change(**value: object) -> dict[str, Any]:
	return {
		"field": "messages",
		"value": {"messaging_product": "whatsapp", "metadata": {"phone_number_id": PHONE_ID}, **value},
	}


def wa_message(kind: str, **part: object) -> dict[str, Any]:
	return {"from": WA_ID, "id": f"wamid.{kind}", "timestamp": "1603059201", "type": kind, **part}


def test_whatsapp_messages_of_every_kind() -> None:
	payload = whatsapp(
		messages_change(
			contacts=[{"profile": {"name": "Kerry Fisher"}, "wa_id": WA_ID}, {"wa_id": "1"}, "x"],
			messages=[
				wa_message("text", text={"body": "Hello"}, context={"id": "wamid.earlier"}),
				wa_message("image", image={"id": "media-1", "caption": "the part"}),
				wa_message("document", document={"id": "media-2"}),
				wa_message("button", button={"text": "Yes please"}),
				wa_message("interactive", interactive={"list_reply": {"title": "Tuesday"}}),
				wa_message("interactive", interactive={"type": "nfm_reply"}),
				wa_message("location", location={"latitude": 1, "longitude": 2}),
				wa_message("text"),
			],
		)
	)
	events = parse_payload(payload)
	assert all(isinstance(e, MessageEvent) for e in events)
	text, image, document, button, listed, unknown_reply, location, empty = (
		e for e in events if isinstance(e, MessageEvent)
	)
	assert text == MessageEvent(
		page_id=PHONE_ID,
		psid=WA_ID,
		timestamp_ms=1603059201000,
		mid="wamid.text",
		is_echo=False,
		text="Hello",
		reply_to_mid="wamid.earlier",
		sender_name="Kerry Fisher",
	)
	assert (image.text, image.attachments) == ("the part", (Attachment(type="image", media_id="media-1"),))
	assert (document.text, document.attachments) == (None, (Attachment(type="file", media_id="media-2"),))
	assert (button.text, listed.text, unknown_reply.text) == ("Yes please", "Tuesday", None)
	assert location.attachments == (Attachment(type="location"),)
	assert (empty.text, empty.attachments) == (None, ())


def test_whatsapp_referral_from_an_ad_or_elsewhere() -> None:
	ad = wa_message("text", text={"body": "hi"}, referral={"source_type": "ad", "source_id": "120"})
	post = wa_message("text", text={"body": "hi"}, referral={"source_type": "post"})
	first, second = parse_payload(whatsapp(messages_change(messages=[ad, post])))
	assert isinstance(first, MessageEvent) and isinstance(second, MessageEvent)
	assert first.referral == Referral(source="ADS", ad_id="120")
	assert second.referral == Referral(source="post")


def test_whatsapp_statuses_and_other_fields() -> None:
	payload = whatsapp(
		messages_change(
			statuses=[
				{"id": "wamid.out", "recipient_id": WA_ID, "status": "read", "timestamp": 1603086313},
				{
					"id": "wamid.bad",
					"recipient_id": WA_ID,
					"status": "failed",
					"timestamp": "1603086314",
					"errors": [{"code": 131047, "title": "Re-engagement message"}],
				},
			]
		),
		{"field": "message_template_status_update", "value": {}},
	)
	other, read, failed = parse_payload(payload)
	assert other == UnhandledEvent(page_id="102290129340398", timestamp_ms=0, kinds=("message_template_status_update",))
	assert read == StatusEvent(page_id=PHONE_ID, psid=WA_ID, timestamp_ms=1603086313000, mid="wamid.out", status="read")
	assert isinstance(failed, StatusEvent)
	assert (failed.status, failed.error) == ("failed", "Re-engagement message")


def test_whatsapp_summary_names_the_phone_number() -> None:
	payload = whatsapp(
		messages_change(messages=[wa_message("text", text={"body": "x"})]),
		messages_change(statuses=[]),
		{"field": "messages", "value": {"metadata": "x"}},
		{"field": "other"},
		"x",
	)
	assert summary(payload) == ("whatsapp_business_account", (PHONE_ID,), ("messages",))


@pytest.mark.parametrize(
	("payload", "message"),
	[
		(whatsapp("x"), r"changes\[0\]: not an object"),
		({"object": "whatsapp_business_account", "entry": [{"id": "1", "changes": {}}]}, "changes: not a list"),
		(whatsapp({"field": "messages"}), "missing 'value'"),
		(whatsapp({"field": "messages", "value": {}}), "missing 'metadata'"),
		(whatsapp(messages_change(messages=["x"])), r"messages\[0\]: not an object"),
		(whatsapp(messages_change(messages={})), "messages: not a list"),
		(whatsapp(messages_change(contacts="x")), "contacts: not a list"),
		(whatsapp(messages_change(messages=[wa_message("text", timestamp="soon")])), "timestamp: not a number"),
		(whatsapp(messages_change(messages=[wa_message("text", referral="x")])), "referral: not an object"),
		(whatsapp(messages_change(statuses=["x"])), r"statuses\[0\]: not an object"),
		(whatsapp(messages_change(statuses=[{"id": "w", "status": "sent", "timestamp": 1}])), "missing 'recipient_id'"),
	],
)
def test_malformed_whatsapp_payloads_fail_loudly(payload: object, message: str) -> None:
	with pytest.raises(PayloadError, match=message):
		parse_payload(payload)
