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

The access token travels only as a query parameter and never appears in an error or log line made
here: transport failures are reported without the URL."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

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
	body: Any  # parsed JSON


Transport = Callable[[str, str, Mapping[str, str], Mapping[str, Any] | None, float], Response]


@dataclass(frozen=True)
class Download:
	content: bytes
	content_type: str | None


Downloader = Callable[[str, int, float], Download]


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
	method: str, url: str, params: Mapping[str, str], body: Mapping[str, Any] | None, timeout: float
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


def requests_downloader(url: str, max_bytes: int, timeout: float) -> Download:
	import requests

	try:
		with requests.get(url, stream=True, timeout=timeout) as reply:
			reply.raise_for_status()
			chunks = []
			total = 0
			for chunk in reply.iter_content(DOWNLOAD_CHUNK_BYTES):
				total += len(chunk)
				if total > max_bytes:
					raise DownloadTooLarge(f"larger than {max_bytes} bytes")
				chunks.append(chunk)
			return Download(content=b"".join(chunks), content_type=reply.headers.get("Content-Type"))
	except requests.RequestException as error:
		raise GraphError(f"Could not download the attachment ({type(error).__name__})") from None


def _error(response: Response) -> GraphError:
	error = response.body.get("error") if isinstance(response.body, dict) else None
	if isinstance(error, dict):
		return GraphError(
			str(error.get("message") or "Graph API error"),
			code=error.get("code"),
			subcode=error.get("error_subcode"),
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
		body: Mapping[str, Any] | None = None,
	) -> Any:
		response = self.transport(
			method, self.url(path), {**(params or {}), "access_token": token}, body, REQUEST_TIMEOUT_S
		)
		if response.status >= 400 or (isinstance(response.body, dict) and "error" in response.body):
			raise _error(response)
		return response.body

	def send(
		self,
		page_id: str,
		token: str,
		psid: str,
		message: Mapping[str, Any],
		reply_to_mid: str | None = None,
		tag: str | None = None,
	) -> SendResult:
		"""Send one message; with ``tag`` (e.g. ``HUMAN_AGENT``) it goes out as a tagged message."""
		body: dict[str, Any] = {
			"recipient": {"id": psid},
			"messaging_type": TAGGED_MESSAGING_TYPE if tag else RESPONSE_MESSAGING_TYPE,
			"message": dict(message),
		}
		if tag:
			body["tag"] = tag
		if reply_to_mid:
			body["reply_to"] = {"mid": reply_to_mid}
		result = self._call("POST", f"{page_id}/messages", token, body=body)
		if not isinstance(result, dict) or not result.get("message_id"):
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
		result = self._call("GET", psid, token, params={"fields": ",".join(fields)})
		if not isinstance(result, dict):
			return {}
		return {key: str(result[key]) for key in fields if result.get(key)}

	def download(self, url: str, max_bytes: int) -> Download:
		return self.downloader(url, max_bytes, DOWNLOAD_TIMEOUT_S)
