# SPDX-License-Identifier: AGPL-3.0-or-later
"""Payload shapes follow Meta's Messenger webhook reference (messages, message_echoes,
message_deliveries, message_reads)."""

import pytest

from meta_messaging.events import (
	Attachment,
	DeliveryEvent,
	MessageEvent,
	PayloadError,
	ReadEvent,
	UnhandledEvent,
	parse_payload,
)

PAGE = "106708345432"
PSID = "2209438295823758"


def envelope(*events, key="messaging", page=PAGE):
	return {"object": "page", "entry": [{"id": page, "time": 1458692752478, key: list(events)}]}


def test_text_message():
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


def test_message_with_attachments_reply_and_quick_reply():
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


def test_echo_reverses_sender_and_recipient():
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


def test_delivery_with_and_without_mids():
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


def test_read():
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


def test_other_events_are_unhandled_not_dropped():
	(event,) = parse_payload(
		envelope(
			{"sender": {"id": PSID}, "recipient": {"id": PAGE}, "timestamp": 3, "postback": {"payload": "GET_STARTED"}}
		)
	)
	assert event == UnhandledEvent(PAGE, 3, ("postback",))


def test_standby_is_unhandled():
	(event,) = parse_payload(
		envelope(
			{"sender": {"id": PSID}, "recipient": {"id": PAGE}, "timestamp": 4, "message": {"mid": "m", "text": "x"}},
			key="standby",
		)
	)
	assert event == UnhandledEvent(PAGE, 4, ("standby",))


def test_events_sorted_oldest_first_across_entries():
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
		({"object": "instagram", "entry": []}, "payload.object"),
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
		(envelope("x"), "messaging[0]: not an object"),
		({"object": "page", "entry": {}}, "payload.entry: not a list"),
		({"object": "page", "entry": [{"id": PAGE, "messaging": "x"}]}, "messaging: not a list"),
	],
)
def test_malformed_payloads_fail_loudly(payload, message):
	with pytest.raises(PayloadError, match=message.replace("[", r"\[").replace("]", r"\]")):
		parse_payload(payload)
