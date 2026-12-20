# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Meta Graph API calls this app makes (no Frappe; HTTP through an injectable transport).

- Send (Messenger Platform → Send Messages): ``POST /<version>/<PAGE_ID>/messages?access_token=<Page
  token>`` with ``{"recipient": {"id": <PSID>}, "messaging_type": "RESPONSE", "message": {...}}``.
  A message outside the 24-hour window carries a tag instead: ``"messaging_type": "MESSAGE_TAG"`` and
  ``"tag": "HUMAN_AGENT"`` (Messenger Platform → Message Tags).
  Success: ``{"recipient_id": ..., "message_id": ...}``. Failure: an ``error`` object with ``code``,
  ``error_subcode`` and ``message``.
- User Profile: ``GET /<PSID>?fields=first_name,last_name`` with the Page token. Needs Meta's Business
  Asset User Profile Access; an empty object means the profile isn't available. An Instagram user's
  profile is ``GET /<IGSID>?fields=name,username`` (Instagram Messaging → User Profile API).
- Instagram messages are sent like Messenger's, through the linked Page: ``POST /<PAGE_ID>/messages``
  with the Instagram-scoped ID as ``recipient.id`` and the Page token.
- WhatsApp Cloud API: ``POST /<PHONE_NUMBER_ID>/messages`` with ``{"messaging_product": "whatsapp",
  "recipient_type": "individual", "to": <wa_id>, "type": "text", "text": {"body": ...}}`` (``context.message_id``
  for a reply), or ``"type": "template"`` with ``{"name", "language": {"code"}, "components": [{"type": "body",
  "parameters": [{"type": "text", "text": ...}]}]}``. Success: ``{"contacts": [{"wa_id"}], "messages": [{"id":
  <wamid>}]}``. Approved templates: ``GET /<WABA_ID>/message_templates`` (``data`` and cursor ``paging``). Media:
  ``GET /<MEDIA_ID>`` answers its ``url``, which is fetched with the token as a Bearer header.

The access token travels only as a query parameter and never appears in an error or log line made
here: transport failures are reported without the URL."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TypedDict, cast

from meta_messaging.jsonshape import is_list, is_object

GRAPH_BASE_URL = "https://graph.facebook.com"
# The version Meta's Send Messages guide uses in its examples (checked 2026-11-23).
DEFAULT_API_VERSION = "v27.0"
REQUEST_TIMEOUT_S = 30
DOWNLOAD_TIMEOUT_S = 60
DOWNLOAD_CHUNK_BYTES = 64 * 1024
RESPONSE_MESSAGING_TYPE = "RESPONSE"
TAGGED_MESSAGING_TYPE = "MESSAGE_TAG"
PROFILE_FIELDS = ("first_name", "last_name")
INSTAGRAM_PROFILE_FIELDS = ("name", "username")
SENDABLE_ATTACHMENT_TYPES = frozenset({"image", "audio", "video", "file"})


@dataclass(frozen=True)
class Response:
	status: int
	body: object  # parsed JSON


Transport = Callable[[str, str, Mapping[str, str], Mapping[str, object] | None, float], Response]


@dataclass(frozen=True)
class Download:
	content: bytes
	content_type: str | None


# url, max_bytes, timeout, headers (WhatsApp media needs the token as an Authorization header).
Downloader = Callable[[str, int, float, Mapping[str, str]], Download]
WHATSAPP_PRODUCT = "whatsapp"
TEMPLATE_FIELDS = ("name", "language", "category", "status", "parameter_format", "components")
TEMPLATE_PAGE_SIZE = 100
# A runaway cursor stops here: no WhatsApp Business Account holds 10 000 templates.
MAX_TEMPLATE_PAGES = 100


class GraphError(Exception):
	"""A Graph API call that failed. ``message`` is Meta's text (safe to show staff); never the token."""

	def __init__(
		self, message: str, code: int | None = None, subcode: int | None = None, status: int | None = None
	) -> None:
		super().__init__(message)
		self.message = message
		self.code = code
		self.subcode = subcode
		self.status = status


class DownloadTooLarge(Exception):
	pass


@dataclass(frozen=True)
class SendResult:
	recipient_id: str
	message_id: str


def requests_transport(
	method: str, url: str, params: Mapping[str, str], body: Mapping[str, object] | None, timeout: float
) -> Response:
	import requests

	try:
		reply = requests.request(method, url, params=dict(params), json=body, timeout=timeout)
	except requests.RequestException as error:
		# The exception text carries the URL with its access_token: report only the kind.
		raise GraphError(f"Could not reach the Graph API ({type(error).__name__})") from None
	try:
		parsed = reply.json()
	except ValueError:
		parsed = None
	return Response(status=reply.status_code, body=parsed)


def requests_downloader(url: str, max_bytes: int, timeout: float, headers: Mapping[str, str] | None = None) -> Download:
	import requests

	try:
		with requests.get(url, stream=True, timeout=timeout, headers=dict(headers or {})) as reply:
			reply.raise_for_status()
			chunks: list[bytes] = []
			total = 0
			for chunk in cast("list[bytes]", reply.iter_content(DOWNLOAD_CHUNK_BYTES)):
				total += len(chunk)
				if total > max_bytes:
					raise DownloadTooLarge(f"larger than {max_bytes} bytes")
				chunks.append(chunk)
			return Download(content=b"".join(chunks), content_type=reply.headers.get("Content-Type"))
	except requests.RequestException as error:
		raise GraphError(f"Could not download the attachment ({type(error).__name__})") from None


def _object(value: object) -> dict[str, object]:
	"""A JSON object from a Graph reply, or an empty one when the part is missing or not an object."""
	if is_object(value):
		return value
	return {}


def _items(value: object) -> list[object]:
	"""A JSON list from a Graph reply, or an empty one when the part is missing or not a list."""
	return value if is_list(value) else []


def _objects(value: object) -> list[dict[str, object]]:
	"""The JSON objects in a Graph reply's list; anything else is skipped."""
	return [_object(item) for item in _items(value) if is_object(item)]


class _ErrorBody(TypedDict, total=False):
	"""The ``error`` object of a failed Graph reply (Meta's Error Codes reference)."""

	message: str
	code: int
	error_subcode: int


def _error(response: Response) -> GraphError:
	body = _object(response.body)
	error = body.get("error")
	if is_object(error):
		err: _ErrorBody = cast("_ErrorBody", error)
		return GraphError(
			str(err.get("message") or "Graph API error"),
			code=err.get("code"),
			subcode=err.get("error_subcode"),
			status=response.status,
		)
	return GraphError(f"Graph API answered HTTP {response.status}", status=response.status)


class GraphClient:
	def __init__(
		self,
		api_version: str = DEFAULT_API_VERSION,
		transport: Transport = requests_transport,
		downloader: Downloader = requests_downloader,
	) -> None:
		self.api_version = api_version
		self.transport = transport
		self.downloader = downloader

	def url(self, path: str) -> str:
		return f"{GRAPH_BASE_URL}/{self.api_version}/{path}"

	def _call(
		self,
		method: str,
		path: str,
		token: str,
		params: Mapping[str, str] | None = None,
		body: Mapping[str, object] | None = None,
	) -> object:
		response = self.transport(
			method, self.url(path), {**(params or {}), "access_token": token}, body, REQUEST_TIMEOUT_S
		)
		if response.status >= 400 or "error" in _object(response.body):
			raise _error(response)
		return response.body

	def send(
		self,
		page_id: str,
		token: str,
		psid: str,
		message: Mapping[str, object],
		reply_to_mid: str | None = None,
		tag: str | None = None,
	) -> SendResult:
		"""Send one message; with ``tag`` (e.g. ``HUMAN_AGENT``) it goes out as a tagged message."""
		body: dict[str, object] = {
			"recipient": {"id": psid},
			"messaging_type": TAGGED_MESSAGING_TYPE if tag else RESPONSE_MESSAGING_TYPE,
			"message": dict(message),
		}
		if tag:
			body["tag"] = tag
		if reply_to_mid:
			body["reply_to"] = {"mid": reply_to_mid}
		result = _object(self._call("POST", f"{page_id}/messages", token, body=body))
		if not result.get("message_id"):
			raise GraphError("The Graph API accepted the message but returned no message id")
		return SendResult(recipient_id=str(result.get("recipient_id") or psid), message_id=str(result["message_id"]))

	def send_text(
		self, page_id: str, token: str, psid: str, text: str, reply_to_mid: str | None = None, tag: str | None = None
	) -> SendResult:
		return self.send(page_id, token, psid, {"text": text}, reply_to_mid, tag)

	def send_attachment_url(self, page_id: str, token: str, psid: str, kind: str, url: str) -> SendResult:
		if kind not in SENDABLE_ATTACHMENT_TYPES:
			raise ValueError(f"cannot send a {kind!r} attachment")
		return self.send(
			page_id, token, psid, {"attachment": {"type": kind, "payload": {"url": url, "is_reusable": True}}}
		)

	def user_profile(self, psid: str, token: str, fields: tuple[str, ...] = PROFILE_FIELDS) -> dict[str, str]:
		"""The person's name fields, or an empty dict when Meta withholds them."""
		result = _object(self._call("GET", psid, token, params={"fields": ",".join(fields)}))
		return {key: str(result[key]) for key in fields if result.get(key)}

	def download(self, url: str, max_bytes: int) -> Download:
		return self.downloader(url, max_bytes, DOWNLOAD_TIMEOUT_S, {})

	# ------------------------------------------------------------ WhatsApp Cloud API

	def send_whatsapp(self, phone_id: str, token: str, to: str, message: Mapping[str, object]) -> SendResult:
		"""Send one WhatsApp message (``message`` carries ``type`` and its part)."""
		body = {"messaging_product": WHATSAPP_PRODUCT, "recipient_type": "individual", "to": to, **message}
		result = _object(self._call("POST", f"{phone_id}/messages", token, body=body))
		messages = _items(result.get("messages"))
		if not messages or not is_object(messages[0]):
			raise GraphError("The Graph API accepted the message but returned no message id")
		contacts = _items(result.get("contacts"))
		contact = _object(contacts[0] if contacts else None)
		return SendResult(recipient_id=str(contact.get("wa_id") or to), message_id=str(_object(messages[0])["id"]))

	def send_whatsapp_text(
		self, phone_id: str, token: str, to: str, text: str, reply_to_mid: str | None = None
	) -> SendResult:
		message: dict[str, object] = {"type": "text", "text": {"body": text}}
		if reply_to_mid:
			message["context"] = {"message_id": reply_to_mid}
		return self.send_whatsapp(phone_id, token, to, message)

	def send_whatsapp_template(
		self, phone_id: str, token: str, to: str, name: str, language: str, parameters: Sequence[str] = ()
	) -> SendResult:
		"""Send an approved template, its body's ``{{1}}``.. filled with ``parameters`` in order."""
		template: dict[str, object] = {"name": name, "language": {"code": language}}
		if parameters:
			template["components"] = [
				{"type": "body", "parameters": [{"type": "text", "text": value} for value in parameters]}
			]
		return self.send_whatsapp(phone_id, token, to, {"type": "template", "template": template})

	def message_templates(self, waba_id: str, token: str) -> list[dict[str, object]]:
		"""Every message template of a WhatsApp Business Account, all pages of them."""
		templates: list[dict[str, object]] = []
		params = {"fields": ",".join(TEMPLATE_FIELDS), "limit": str(TEMPLATE_PAGE_SIZE)}
		for _page in range(MAX_TEMPLATE_PAGES):
			raw = self._call("GET", f"{waba_id}/message_templates", token, params=params)
			if not is_object(raw):
				break
			result = _object(raw)
			templates += _objects(result.get("data"))
			paging = _object(result.get("paging"))
			after = _object(paging.get("cursors")).get("after")
			if not (paging.get("next") and after):
				break
			params = {**params, "after": str(after)}
		return templates

	def download_media(self, media_id: str, token: str, max_bytes: int) -> Download:
		"""A WhatsApp media file: its URL from the Graph API, then the file with the token as a Bearer header."""
		url = _object(self._call("GET", media_id, token)).get("url")
		if not url:
			raise GraphError("The Graph API returned no URL for the media")
		return self.downloader(str(url), max_bytes, DOWNLOAD_TIMEOUT_S, {"Authorization": f"Bearer {token}"})
