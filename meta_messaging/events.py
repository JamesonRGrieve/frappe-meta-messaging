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
shape doesn't match raises ``PayloadError`` naming the missing part, never a silent skip.

WhatsApp Cloud API (``"object": "whatsapp_business_account"``) has its own shape: ``entry[].changes[]``
with ``field`` and ``value``; a ``messages`` change's value carries ``metadata.phone_number_id`` (the
business number, this app's channel key), ``contacts[]`` (``wa_id`` and ``profile.name``), ``messages[]``
(``from``, ``id``, ``timestamp`` in seconds as a string, ``type`` and a part named by the type: ``text.body``;
``image``/``audio``/``video``/``document``/``sticker`` with a media ``id`` and an optional ``caption``;
``button.text``; ``interactive.button_reply``/``list_reply`` with a ``title``; ``context.id`` for a reply;
``referral`` from a Click-to-WhatsApp ad, ``source_type`` and ``source_id``) and ``statuses[]`` (``id``
of the business's own message, ``recipient_id``, ``status`` sent/delivered/read/failed, ``timestamp`` and,
when failed, ``errors[]`` with a ``title``). Other change fields come back unhandled."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TypedDict, cast

from meta_messaging.jsonshape import is_list, is_object

MESSENGER_OBJECT = "page"
INSTAGRAM_OBJECT = "instagram"
WHATSAPP_OBJECT = "whatsapp_business_account"
OBJECTS = (MESSENGER_OBJECT, INSTAGRAM_OBJECT, WHATSAPP_OBJECT)
# WhatsApp media message types, and the attachment type each becomes (a document is a file).
WHATSAPP_MEDIA = {"image": "image", "audio": "audio", "video": "video", "document": "file", "sticker": "sticker"}
WHATSAPP_CHANGE_KINDS = ("messages", "statuses")
WHATSAPP_AD = "ad"
KNOWN_EVENT_KEYS = ("message", "delivery", "read")
ENVELOPE_KEYS = ("sender", "recipient", "timestamp")
BATCH_KEYS = ("messaging", "standby")


class PayloadError(ValueError):
	"""A webhook payload that doesn't have the documented shape."""


@dataclass(frozen=True)
class Attachment:
	"""A Messenger attachment has a ``url``; a WhatsApp one a ``media_id`` fetched through the Graph API."""

	type: str
	url: str | None = None
	sticker_id: str | None = None
	media_id: str | None = None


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
	# The name the payload itself gives the person (WhatsApp's contacts[].profile.name).
	sender_name: str | None = None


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
class StatusEvent:
	"""A WhatsApp message the business sent (``mid``) changed status: sent, delivered, read or failed."""

	page_id: str
	psid: str
	timestamp_ms: int
	mid: str
	status: str
	error: str | None = None


@dataclass(frozen=True)
class UnhandledEvent:
	page_id: str
	timestamp_ms: int
	kinds: tuple[str, ...] = field(default_factory=tuple)


Event = MessageEvent | DeliveryEvent | ReadEvent | ReferralEvent | StatusEvent | UnhandledEvent


def _require(mapping: object, key: str, where: str) -> object:
	if not is_object(mapping) or key not in mapping:
		raise PayloadError(f"{where}: missing {key!r}")
	return mapping[key]


def _id(mapping: object, key: str, where: str) -> str:
	value = _require(_require(mapping, key, where), "id", f"{where}.{key}")
	if not isinstance(value, str | int) or value == "":
		raise PayloadError(f"{where}.{key}.id: not an id")
	return str(value)


def _int(value: object, where: str) -> int:
	if isinstance(value, bool) or not isinstance(value, int | float):
		raise PayloadError(f"{where}: not a number")
	return int(value)


def _attachments(raw: object, where: str) -> tuple[Attachment, ...]:
	if raw is None:
		return ()
	if not is_list(raw):
		raise PayloadError(f"{where}: not a list")
	parsed: list[Attachment] = []
	for index, item in enumerate(raw):
		kind = _require(item, "type", f"{where}[{index}]")
		payload = _object(cast("dict[str, object]", item).get("payload") or {}, f"{where}[{index}].payload")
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


def _text(value: object) -> str | None:
	return None if value is None or value == "" else str(value)


def _referral(raw: object, where: str) -> Referral:
	data = _object(raw, where)
	return Referral(source=_text(data.get("source")), ref=_text(data.get("ref")), ad_id=_text(data.get("ad_id")))


def _has_psid(event: dict[str, object]) -> bool:
	sender = event.get("sender")
	return is_object(sender) and "id" in sender


class _MessengerMessage(TypedDict, total=False):
	"""The parts of a Messenger or Instagram ``message`` that are copied through as the text they are."""

	text: str
	metadata: str


class _ReplyTo(TypedDict, total=False):
	mid: str


class _QuickReply(TypedDict, total=False):
	payload: str


def _message(page_id: str, event: dict[str, object], timestamp: int, where: str) -> MessageEvent:
	message = _object(event["message"], f"{where}.message")
	is_echo = bool(message.get("is_echo"))
	# An echo is the Page's own message: the person is the recipient.
	psid = _id(event, "recipient" if is_echo else "sender", where)
	texts: _MessengerMessage = cast("_MessengerMessage", message)
	reply_to: _ReplyTo = cast("_ReplyTo", _object_or_empty(message.get("reply_to")))
	quick_reply: _QuickReply = cast("_QuickReply", _object_or_empty(message.get("quick_reply")))
	app_id = message.get("app_id")
	referral = message.get("referral")
	return MessageEvent(
		page_id=page_id,
		psid=psid,
		timestamp_ms=timestamp,
		mid=str(_require(message, "mid", f"{where}.message")),
		is_echo=is_echo,
		text=texts.get("text"),
		attachments=_attachments(message.get("attachments"), f"{where}.message.attachments"),
		reply_to_mid=reply_to.get("mid"),
		quick_reply_payload=quick_reply.get("payload"),
		app_id=str(app_id) if app_id is not None else None,
		metadata=texts.get("metadata"),
		referral=_referral(referral, f"{where}.message.referral") if referral is not None else None,
	)


def _event(page_id: str, raw_event: object, where: str) -> Event:
	event = _object(raw_event, where)
	timestamp = _int(_require(event, "timestamp", where), f"{where}.timestamp")
	if "message" in event:
		return _message(page_id, event, timestamp, where)
	if "delivery" in event:
		delivery = event["delivery"]
		mids = _object_or_empty(_require(event, "delivery", where)).get("mids") if is_object(delivery) else None
		if mids is not None and not is_list(mids):
			raise PayloadError(f"{where}.delivery.mids: not a list")
		return DeliveryEvent(
			page_id=page_id,
			psid=_id(event, "sender", where),
			timestamp_ms=timestamp,
			watermark_ms=_int(_require(delivery, "watermark", f"{where}.delivery"), f"{where}.delivery.watermark"),
			mids=tuple(str(mid) for mid in cast("list[object]", mids) or ()),
		)
	if "read" in event:
		read = event["read"]
		if is_object(read) and "watermark" not in read and "mid" in read:
			read_obj = read
			return ReadEvent(
				page_id=page_id, psid=_id(event, "sender", where), timestamp_ms=timestamp, mid=str(read_obj["mid"])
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
	elif is_object(postback) and postback.get("referral") is not None:
		raw, part = postback["referral"], f"{where}.postback.referral"
	else:
		raw, part = None, where
	if raw is not None and _has_psid(event):
		return ReferralEvent(
			page_id=page_id, psid=_id(event, "sender", where), timestamp_ms=timestamp, referral=_referral(raw, part)
		)
	kinds = tuple(sorted(key for key in event if key not in ENVELOPE_KEYS))
	return UnhandledEvent(page_id=page_id, timestamp_ms=timestamp, kinds=kinds)


def _seconds(value: object, where: str) -> int:
	"""WhatsApp's timestamps: epoch seconds, sent as a string of digits."""
	if isinstance(value, str) and value.isdigit():
		return int(value)
	return _int(value, where)


def _list(value: object, where: str) -> list[object]:
	if value is None:
		return []
	if not is_list(value):
		raise PayloadError(f"{where}: not a list")
	return value


def _object(value: object, where: str) -> dict[str, object]:
	if not is_object(value):
		raise PayloadError(f"{where}: not an object")
	return value


def _array(value: object) -> list[object]:
	"""An optional list: the list, or an empty one when it is missing or not a list."""
	if is_list(value):
		return value
	return []


def _object_or_empty(value: object) -> dict[str, object]:
	"""An optional part: the object, or an empty one when it is missing or not an object."""
	if is_object(value):
		return value
	return {}


def _whatsapp_part(message: dict[str, object], kind: str) -> tuple[str | None, tuple[Attachment, ...]]:
	"""A WhatsApp message's text and attachments, from the part its type names."""
	part = _object_or_empty(message.get(kind))
	if kind == "text":
		return _text(part.get("body")), ()
	if kind in WHATSAPP_MEDIA:
		media = Attachment(type=WHATSAPP_MEDIA[kind], media_id=_text(part.get("id")))
		return _text(part.get("caption")), (media,)
	if kind == "button":
		return _text(part.get("text")), ()
	if kind == "interactive":
		reply = _object_or_empty(part.get("button_reply") or part.get("list_reply"))
		return _text(reply.get("title")), ()
	# location, contacts, reaction, unsupported, ...: shown as a label.
	return None, (Attachment(type=kind),)


def _whatsapp_referral(raw: object, where: str) -> Referral | None:
	if raw is None:
		return None
	referral = _object(raw, where)
	ad = referral.get("source_type") == WHATSAPP_AD
	return Referral(source="ADS" if ad else _text(referral.get("source_type")), ad_id=_text(referral.get("source_id")))


def _whatsapp_message(phone_id: str, raw: object, names: dict[str, str], where: str) -> MessageEvent:
	message = _object(raw, where)
	wa_id = str(_require(message, "from", where))
	kind = str(_require(message, "type", where))
	text, attachments = _whatsapp_part(message, kind)
	return MessageEvent(
		page_id=phone_id,
		psid=wa_id,
		timestamp_ms=_seconds(_require(message, "timestamp", where), f"{where}.timestamp") * 1000,
		mid=str(_require(message, "id", where)),
		is_echo=False,
		text=text,
		attachments=attachments,
		reply_to_mid=_text(_object_or_empty(message.get("context")).get("id")),
		referral=_whatsapp_referral(message.get("referral"), f"{where}.referral"),
		sender_name=names.get(wa_id),
	)


def _whatsapp_status(phone_id: str, raw: object, where: str) -> StatusEvent:
	status = _object(raw, where)
	errors = _array(status.get("errors"))
	first = _object_or_empty(errors[0] if errors else None)
	return StatusEvent(
		page_id=phone_id,
		psid=str(_require(status, "recipient_id", where)),
		timestamp_ms=_seconds(_require(status, "timestamp", where), f"{where}.timestamp") * 1000,
		mid=str(_require(status, "id", where)),
		status=str(_require(status, "status", where)),
		error=_text(first.get("title") or first.get("message")),
	)


def _contact_names(contacts: list[object]) -> dict[str, str]:
	"""WhatsApp ID → the name the person's profile gives, for the contacts that have one."""
	names: dict[str, str] = {}
	for raw in contacts:
		contact = _object_or_empty(raw)
		name = _object_or_empty(contact.get("profile")).get("name")
		if name:
			names[str(contact.get("wa_id"))] = str(name)
	return names


def _whatsapp(entry: dict[str, object], where: str) -> list[Event]:
	"""The events in one WhatsApp entry's changes."""
	events: list[Event] = []
	for index, raw in enumerate(_list(entry.get("changes"), f"{where}.changes")):
		part = f"{where}.changes[{index}]"
		change = _object(raw, part)
		if change.get("field") != "messages":
			events.append(UnhandledEvent(page_id=str(entry["id"]), timestamp_ms=0, kinds=(str(change.get("field")),)))
			continue
		value = _object(_require(change, "value", part), f"{part}.value")
		metadata = _require(value, "metadata", f"{part}.value")
		phone_id = str(_require(metadata, "phone_number_id", f"{part}.value.metadata"))
		names = _contact_names(_list(value.get("contacts"), f"{part}.value.contacts"))
		for position, message in enumerate(_list(value.get("messages"), f"{part}.value.messages")):
			events.append(_whatsapp_message(phone_id, message, names, f"{part}.value.messages[{position}]"))
		for position, status in enumerate(_list(value.get("statuses"), f"{part}.value.statuses")):
			events.append(_whatsapp_status(phone_id, status, f"{part}.value.statuses[{position}]"))
	return events


def parse_payload(payload: object) -> list[Event]:
	"""Every event in a Messenger, Instagram or WhatsApp webhook payload, oldest first."""
	kind = _require(payload, "object", "payload")
	if kind not in OBJECTS:
		raise PayloadError(f"payload.object: {kind!r} is not one of {OBJECTS!r}")
	entries = _list(_require(payload, "entry", "payload"), "payload.entry")
	events: list[Event] = []
	for index, raw_entry in enumerate(entries):
		where = f"entry[{index}]"
		page_id = str(_require(raw_entry, "id", where))
		entry = _object(raw_entry, where)
		if kind == WHATSAPP_OBJECT:
			events += _whatsapp(entry, where)
			continue
		# Standby events (another app holds the thread) are not this app's to answer; record them unhandled.
		for key in BATCH_KEYS:
			batch = _list(entry.get(key), f"{where}.{key}")
			for position, event in enumerate(batch):
				parsed = _event(page_id, event, f"{where}.{key}[{position}]")
				if key == "standby":
					parsed = UnhandledEvent(page_id=page_id, timestamp_ms=parsed.timestamp_ms, kinds=("standby",))
				events.append(parsed)
	return sorted(events, key=lambda e: e.timestamp_ms)


def _whatsapp_changes(changes: object) -> list[tuple[str | None, dict[str, object]]]:
	"""Each WhatsApp change's phone number ID (if it names one) and value, skipping what isn't an object."""
	found: list[tuple[str | None, dict[str, object]]] = []
	for change in _array(changes):
		value = _object_or_empty(_object_or_empty(change).get("value"))
		if not value:
			continue
		phone_id = _object_or_empty(value.get("metadata")).get("phone_number_id")
		found.append((str(phone_id) if phone_id else None, value))
	return found


def summary(payload: object) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
	"""A payload's object, Page IDs and event kinds, for a stored event's label. Never raises: a payload
	``parse_payload`` refuses is still stored, and still gets a label."""
	body = _object_or_empty(payload)
	pages: list[str] = []
	kinds: set[str] = set()
	for raw in _array(body.get("entry")):
		if not is_object(raw):
			continue
		entry = _object_or_empty(raw)
		# A WhatsApp entry is named by its business account; its changes name the phone number, the channel's key.
		changes = entry.get("changes")
		if "id" in entry and str(entry["id"]) not in pages and not is_list(changes):
			pages.append(str(entry["id"]))
		for phone_id, value in _whatsapp_changes(changes):
			if phone_id and phone_id not in pages:
				pages.append(phone_id)
			kinds.update(key for key in WHATSAPP_CHANGE_KINDS if value.get(key))
		for key in BATCH_KEYS:
			for event in _array(entry.get(key)):
				if is_object(event):
					kinds.update(name for name in _object_or_empty(event) if name not in ENVELOPE_KEYS)
	return str(body.get("object") or ""), tuple(pages), tuple(sorted(kinds))
