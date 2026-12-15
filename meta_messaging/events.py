# SPDX-License-Identifier: AGPL-3.0-or-later
"""Messenger and Instagram webhook payloads → typed events (pure, no Frappe).

Envelope (Meta, Messenger Platform → Webhooks): ``{"object": "page", "entry": [{"id": <Page ID>,
"time": <ms>, "messaging": [<event>]}]}``. Instagram Messaging uses the same envelope and event shapes
with ``"object": "instagram"`` and the Instagram professional account's ID as ``entry.id`` (the person's
``sender.id`` is then an Instagram-scoped ID). Each event has ``sender.id``, ``recipient.id`` and
``timestamp`` plus one of:

- ``message``: a person wrote to the Page (``sender`` = PSID, ``recipient`` = Page). ``mid``, ``text``,
  ``attachments[]`` (``type`` + ``payload.url``, or ``payload.sticker_id``), ``reply_to.mid``,
  ``quick_reply.payload``, and ``referral`` when the person wrote from a Click-to-Messenger ad.
- ``message`` with ``is_echo: true``: the Page sent a message, from this app or from Meta's own inbox.
  Sender and recipient are reversed (``sender`` = Page, ``recipient`` = PSID).
- ``delivery``: ``mids[]`` (may be absent) and ``watermark``: everything sent before it was delivered.
- ``read``: ``watermark``: everything sent at or before it was read. Instagram's read event
  (``messaging_seen``) carries the ``mid`` of the message read instead.
- ``referral`` (an existing thread opened from an m.me link or an ad), or ``postback.referral`` (a Get
  Started tap on a new thread from one): where the conversation started (``source`` ADS or SHORTLINK,
  ``ref``, ``ad_id``). Both come back as ``ReferralEvent``; one whose sender has no PSID (``user_ref``,
  the chat plugin) is unhandled.

Anything else (postbacks without a referral, reactions, handovers, ...) is returned as ``UnhandledEvent``
so the caller can log it. Retries can reorder events, so they come back sorted by timestamp. A payload whose
shape doesn't match raises ``PayloadError`` naming the missing part, never a silent skip."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

MESSENGER_OBJECT = "page"
INSTAGRAM_OBJECT = "instagram"
OBJECTS = (MESSENGER_OBJECT, INSTAGRAM_OBJECT)
KNOWN_EVENT_KEYS = ("message", "delivery", "read")
ENVELOPE_KEYS = ("sender", "recipient", "timestamp")
BATCH_KEYS = ("messaging", "standby")


class PayloadError(ValueError):
	"""A webhook payload that doesn't have the documented shape."""


@dataclass(frozen=True)
class Attachment:
	type: str
	url: str | None = None
	sticker_id: str | None = None


@dataclass(frozen=True)
class Referral:
	"""Where a conversation started: an m.me link's ``ref``, or a Click-to-Messenger ad (``ad_id``, and the
	``ref`` the ad sets)."""

	source: str | None = None
	ref: str | None = None
	ad_id: str | None = None


@dataclass(frozen=True)
class MessageEvent:
	"""A message in a conversation between a Page and a person (``psid``), either direction."""

	page_id: str
	psid: str
	timestamp_ms: int
	mid: str
	is_echo: bool
	text: str | None = None
	attachments: tuple[Attachment, ...] = ()
	reply_to_mid: str | None = None
	quick_reply_payload: str | None = None
	app_id: str | None = None
	metadata: str | None = None
	referral: Referral | None = None


@dataclass(frozen=True)
class DeliveryEvent:
	page_id: str
	psid: str
	timestamp_ms: int
	watermark_ms: int
	mids: tuple[str, ...] = ()


@dataclass(frozen=True)
class ReadEvent:
	"""Messenger reads up to ``watermark_ms``; Instagram reads one message, ``mid``, and those before it."""

	page_id: str
	psid: str
	timestamp_ms: int
	watermark_ms: int | None = None
	mid: str | None = None


@dataclass(frozen=True)
class ReferralEvent:
	page_id: str
	psid: str
	timestamp_ms: int
	referral: Referral


@dataclass(frozen=True)
class UnhandledEvent:
	page_id: str
	timestamp_ms: int
	kinds: tuple[str, ...] = field(default_factory=tuple)


Event = MessageEvent | DeliveryEvent | ReadEvent | ReferralEvent | UnhandledEvent


def _require(mapping: Any, key: str, where: str) -> Any:
	if not isinstance(mapping, dict) or key not in mapping:
		raise PayloadError(f"{where}: missing {key!r}")
	return mapping[key]


def _id(mapping: Any, key: str, where: str) -> str:
	value = _require(_require(mapping, key, where), "id", f"{where}.{key}")
	if not isinstance(value, str | int) or value == "":
		raise PayloadError(f"{where}.{key}.id: not an id")
	return str(value)


def _int(value: Any, where: str) -> int:
	if isinstance(value, bool) or not isinstance(value, int | float):
		raise PayloadError(f"{where}: not a number")
	return int(value)


def _attachments(raw: Any, where: str) -> tuple[Attachment, ...]:
	if raw is None:
		return ()
	if not isinstance(raw, list):
		raise PayloadError(f"{where}: not a list")
	parsed = []
	for index, item in enumerate(raw):
		kind = _require(item, "type", f"{where}[{index}]")
		payload = item.get("payload") or {}
		if not isinstance(payload, dict):
			raise PayloadError(f"{where}[{index}].payload: not an object")
		url = payload.get("url")
		sticker = payload.get("sticker_id")
		parsed.append(
			Attachment(
				type=str(kind),
				url=str(url) if url else None,
				sticker_id=str(sticker) if sticker is not None else None,
			)
		)
	return tuple(parsed)


def _text(value: Any) -> str | None:
	return None if value is None or value == "" else str(value)


def _referral(raw: Any, where: str) -> Referral:
	if not isinstance(raw, dict):
		raise PayloadError(f"{where}: not an object")
	return Referral(source=_text(raw.get("source")), ref=_text(raw.get("ref")), ad_id=_text(raw.get("ad_id")))


def _has_psid(event: dict[str, Any]) -> bool:
	sender = event.get("sender")
	return isinstance(sender, dict) and "id" in sender


def _message(page_id: str, event: dict[str, Any], timestamp: int, where: str) -> MessageEvent:
	message = event["message"]
	if not isinstance(message, dict):
		raise PayloadError(f"{where}.message: not an object")
	is_echo = bool(message.get("is_echo"))
	# An echo is the Page's own message: the person is the recipient.
	psid = _id(event, "recipient" if is_echo else "sender", where)
	reply_to = message.get("reply_to")
	quick_reply = message.get("quick_reply")
	app_id = message.get("app_id")
	referral = message.get("referral")
	return MessageEvent(
		page_id=page_id,
		psid=psid,
		timestamp_ms=timestamp,
		mid=str(_require(message, "mid", f"{where}.message")),
		is_echo=is_echo,
		text=message.get("text"),
		attachments=_attachments(message.get("attachments"), f"{where}.message.attachments"),
		reply_to_mid=reply_to.get("mid") if isinstance(reply_to, dict) else None,
		quick_reply_payload=quick_reply.get("payload") if isinstance(quick_reply, dict) else None,
		app_id=str(app_id) if app_id is not None else None,
		metadata=message.get("metadata"),
		referral=_referral(referral, f"{where}.message.referral") if referral is not None else None,
	)


def _event(page_id: str, event: Any, where: str) -> Event:
	if not isinstance(event, dict):
		raise PayloadError(f"{where}: not an object")
	timestamp = _int(_require(event, "timestamp", where), f"{where}.timestamp")
	if "message" in event:
		return _message(page_id, event, timestamp, where)
	if "delivery" in event:
		delivery = event["delivery"]
		mids = _require(event, "delivery", where).get("mids") if isinstance(delivery, dict) else None
		if mids is not None and not isinstance(mids, list):
			raise PayloadError(f"{where}.delivery.mids: not a list")
		return DeliveryEvent(
			page_id=page_id,
			psid=_id(event, "sender", where),
			timestamp_ms=timestamp,
			watermark_ms=_int(_require(delivery, "watermark", f"{where}.delivery"), f"{where}.delivery.watermark"),
			mids=tuple(str(mid) for mid in mids or ()),
		)
	if "read" in event:
		read = event["read"]
		if isinstance(read, dict) and "watermark" not in read and "mid" in read:
			return ReadEvent(
				page_id=page_id, psid=_id(event, "sender", where), timestamp_ms=timestamp, mid=str(read["mid"])
			)
		return ReadEvent(
			page_id=page_id,
			psid=_id(event, "sender", where),
			timestamp_ms=timestamp,
			watermark_ms=_int(_require(read, "watermark", f"{where}.read"), f"{where}.read.watermark"),
		)
	postback = event.get("postback")
	if "referral" in event:
		raw, part = event["referral"], f"{where}.referral"
	elif isinstance(postback, dict) and postback.get("referral") is not None:
		raw, part = postback["referral"], f"{where}.postback.referral"
	else:
		raw, part = None, where
	if raw is not None and _has_psid(event):
		return ReferralEvent(
			page_id=page_id, psid=_id(event, "sender", where), timestamp_ms=timestamp, referral=_referral(raw, part)
		)
	kinds = tuple(sorted(key for key in event if key not in ENVELOPE_KEYS))
	return UnhandledEvent(page_id=page_id, timestamp_ms=timestamp, kinds=kinds)


def parse_payload(payload: Any) -> list[Event]:
	"""Every event in a Messenger or Instagram webhook payload, oldest first."""
	if _require(payload, "object", "payload") not in OBJECTS:
		raise PayloadError(f"payload.object: {payload['object']!r} is not one of {OBJECTS!r}")
	entries = _require(payload, "entry", "payload")
	if not isinstance(entries, list):
		raise PayloadError("payload.entry: not a list")
	events: list[Event] = []
	for index, entry in enumerate(entries):
		where = f"entry[{index}]"
		page_id = str(_require(entry, "id", where))
		# Standby events (another app holds the thread) are not this app's to answer; record them unhandled.
		for key in BATCH_KEYS:
			batch = entry.get(key) or []
			if not isinstance(batch, list):
				raise PayloadError(f"{where}.{key}: not a list")
			for position, event in enumerate(batch):
				parsed = _event(page_id, event, f"{where}.{key}[{position}]")
				if key == "standby":
					parsed = UnhandledEvent(page_id=page_id, timestamp_ms=parsed.timestamp_ms, kinds=("standby",))
				events.append(parsed)
	return sorted(events, key=lambda e: e.timestamp_ms)


def summary(payload: Any) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
	"""A payload's object, Page IDs and event kinds, for a stored event's label. Never raises: a payload
	``parse_payload`` refuses is still stored, and still gets a label."""
	if not isinstance(payload, dict):
		return "", (), ()
	pages: list[str] = []
	kinds: set[str] = set()
	entries = payload.get("entry")
	for entry in entries if isinstance(entries, list) else []:
		if not isinstance(entry, dict):
			continue
		if "id" in entry and str(entry["id"]) not in pages:
			pages.append(str(entry["id"]))
		for key in BATCH_KEYS:
			batch = entry.get(key)
			for event in batch if isinstance(batch, list) else []:
				if isinstance(event, dict):
					kinds.update(name for name in event if name not in ENVELOPE_KEYS)
	return str(payload.get("object") or ""), tuple(pages), tuple(sorted(kinds))
