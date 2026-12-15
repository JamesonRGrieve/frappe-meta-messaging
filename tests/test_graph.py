# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Graph client against a recording transport that answers with the documented response shapes."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Any

import pytest
import requests

from meta_messaging import graph
from meta_messaging.graph import DEFAULT_API_VERSION, Download, GraphClient, GraphError, Response, SendResult

PAGE = "106708345432"
PSID = "2209438295823758"
TOKEN = "page-token-secret"


class Recorder:
	def __init__(self, *responses: Response) -> None:
		self.responses = list(responses)
		self.calls: list[tuple[str, str, dict[str, str], Mapping[str, Any] | None, float]] = []

	def __call__(
		self, method: str, url: str, params: Mapping[str, str], body: Mapping[str, Any] | None, timeout: float
	) -> Response:
		self.calls.append((method, url, dict(params), body, timeout))
		return self.responses.pop(0)


def test_send_text_request_and_result() -> None:
	transport = Recorder(Response(200, {"recipient_id": PSID, "message_id": "m_AG5Hz2U"}))
	result = GraphClient(transport=transport).send_text(PAGE, TOKEN, PSID, "Hello, world!")
	assert result == SendResult(recipient_id=PSID, message_id="m_AG5Hz2U")
	((method, url, params, body, timeout),) = transport.calls
	assert method == "POST"
	assert url == f"https://graph.facebook.com/{DEFAULT_API_VERSION}/{PAGE}/messages"
	assert params == {"access_token": TOKEN}
	assert body == {"recipient": {"id": PSID}, "messaging_type": "RESPONSE", "message": {"text": "Hello, world!"}}
	assert timeout > 0


def test_send_with_a_tag_is_a_tagged_message() -> None:
	transport = Recorder(Response(200, {"recipient_id": PSID, "message_id": "m_tag"}))
	GraphClient(transport=transport).send_text(PAGE, TOKEN, PSID, "Back to you", tag="HUMAN_AGENT")
	assert transport.calls[0][3] == {
		"recipient": {"id": PSID},
		"messaging_type": "MESSAGE_TAG",
		"message": {"text": "Back to you"},
		"tag": "HUMAN_AGENT",
	}


def test_send_reply_carries_reply_to() -> None:
	transport = Recorder(Response(200, {"recipient_id": PSID, "message_id": "m_2"}))
	GraphClient(transport=transport).send_text(PAGE, TOKEN, PSID, "yes", reply_to_mid="m_1")
	assert transport.calls[0][3]["reply_to"] == {"mid": "m_1"}


def test_send_attachment_by_url() -> None:
	transport = Recorder(Response(200, {"recipient_id": PSID, "message_id": "m_3"}))
	GraphClient(transport=transport).send_attachment_url(PAGE, TOKEN, PSID, "image", "https://x/y.jpg")
	assert transport.calls[0][3]["message"] == {
		"attachment": {"type": "image", "payload": {"url": "https://x/y.jpg", "is_reusable": True}}
	}
	with pytest.raises(ValueError):
		GraphClient(transport=Recorder()).send_attachment_url(PAGE, TOKEN, PSID, "sticker", "https://x")


def test_graph_error_carries_meta_message_and_codes_but_not_token() -> None:
	transport = Recorder(
		Response(
			400,
			{
				"error": {
					"message": "(#551) This person isn't available right now.",
					"code": 551,
					"error_subcode": 1545041,
				}
			},
		)
	)
	with pytest.raises(GraphError) as caught:
		GraphClient(transport=transport).send_text(PAGE, TOKEN, PSID, "hi")
	assert caught.value.code == 551
	assert caught.value.subcode == 1545041
	assert caught.value.status == 400
	assert TOKEN not in str(caught.value)


def test_error_without_body_and_missing_message_id() -> None:
	with pytest.raises(GraphError, match="HTTP 502"):
		GraphClient(transport=Recorder(Response(502, None))).send_text(PAGE, TOKEN, PSID, "hi")
	with pytest.raises(GraphError, match="no message id"):
		GraphClient(transport=Recorder(Response(200, {"recipient_id": PSID}))).send_text(PAGE, TOKEN, PSID, "hi")


def test_user_profile_fields_and_empty_profile() -> None:
	transport = Recorder(Response(200, {"first_name": "Ada", "last_name": "Lovelace", "id": PSID}), Response(200, {}))
	client = GraphClient(api_version="v26.0", transport=transport)
	assert client.user_profile(PSID, TOKEN) == {"first_name": "Ada", "last_name": "Lovelace"}
	assert client.user_profile(PSID, TOKEN) == {}
	method, url, params, body, _ = transport.calls[0]
	assert (method, url, body) == ("GET", f"https://graph.facebook.com/v26.0/{PSID}", None)
	assert params == {"fields": "first_name,last_name", "access_token": TOKEN}


def test_instagram_profile_asks_for_name_and_username() -> None:
	transport = Recorder(Response(200, {"name": "Grace Hopper", "username": "amazinggrace", "id": PSID}))
	profile = GraphClient(transport=transport).user_profile(PSID, TOKEN, graph.INSTAGRAM_PROFILE_FIELDS)
	assert profile == {"name": "Grace Hopper", "username": "amazinggrace"}
	assert transport.calls[0][2] == {"fields": "name,username", "access_token": TOKEN}


def test_download_goes_through_the_downloader() -> None:
	seen: list[tuple[str, int, dict[str, str]]] = []

	def downloader(url: str, max_bytes: int, timeout: float, headers: Mapping[str, str]) -> Download:
		seen.append((url, max_bytes, dict(headers)))
		return Download(b"png", "image/png")

	assert GraphClient(downloader=downloader).download("https://cdn/x.png", 10) == Download(b"png", "image/png")
	assert seen == [("https://cdn/x.png", 10, {})]


def test_profile_that_is_not_an_object_is_empty() -> None:
	assert GraphClient(transport=Recorder(Response(200, None))).user_profile(PSID, TOKEN) == {}


# The real transports, against a stand-in for requests: Meta is never called.


class FakeReply:
	def __init__(
		self,
		status: int = 200,
		body: bytes = b"",
		json_body: object = None,
		headers: dict[str, str] | None = None,
		error: Exception | None = None,
	) -> None:
		self.status_code = status
		self.body = body
		self.json_body = json_body
		self.headers = headers or {}
		self.error = error

	def json(self) -> object:
		if self.json_body is None:
			raise ValueError("not JSON")
		return self.json_body

	def raise_for_status(self) -> None:
		if self.error:
			raise self.error

	def iter_content(self, size: int) -> Iterator[bytes]:
		assert size == graph.DOWNLOAD_CHUNK_BYTES
		yield from (self.body[i : i + 2] for i in range(0, len(self.body), 2))

	def __enter__(self) -> FakeReply:
		return self

	def __exit__(self, *_exc: object) -> bool:
		return False


def test_requests_transport_sends_json_and_parses_the_reply(monkeypatch: pytest.MonkeyPatch) -> None:
	seen: list[tuple[str, str, object, object, float]] = []

	def request(method: str, url: str, params: object, json: object, timeout: float) -> FakeReply:
		seen.append((method, url, params, json, timeout))
		return FakeReply(200, json_body={"message_id": "m"})

	monkeypatch.setattr(requests, "request", request)
	reply = graph.requests_transport("POST", "https://graph/x", {"access_token": TOKEN}, {"a": 1}, 5)
	assert reply == Response(200, {"message_id": "m"})
	assert seen == [("POST", "https://graph/x", {"access_token": TOKEN}, {"a": 1}, 5)]


def test_requests_transport_reply_without_json(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setattr(requests, "request", lambda *_args, **_kwargs: FakeReply(502))
	assert graph.requests_transport("GET", "https://graph/x", {}, None, 5) == Response(502, None)


def test_requests_transport_failure_hides_the_token(monkeypatch: pytest.MonkeyPatch) -> None:
	def request(*_args: object, **_kwargs: object) -> FakeReply:
		raise requests.ConnectionError(f"https://graph/x?access_token={TOKEN}")

	monkeypatch.setattr(requests, "request", request)
	with pytest.raises(GraphError) as raised:
		graph.requests_transport("GET", "https://graph/x", {"access_token": TOKEN}, None, 5)
	assert "ConnectionError" in str(raised.value)
	assert TOKEN not in str(raised.value)


def test_requests_downloader_streams_within_the_limit(monkeypatch: pytest.MonkeyPatch) -> None:
	reply = FakeReply(body=b"abcde", headers={"Content-Type": "image/png"})
	seen: list[object] = []

	def get(url: str, stream: bool, timeout: float, headers: dict[str, str]) -> FakeReply:
		seen.append(headers)
		return reply

	monkeypatch.setattr(requests, "get", get)
	assert graph.requests_downloader("https://cdn/x.png", 5, 5) == Download(b"abcde", "image/png")
	assert graph.requests_downloader("https://cdn/x.png", 5, 5, {"Authorization": "Bearer t"}).content == b"abcde"
	assert seen == [{}, {"Authorization": "Bearer t"}]


def test_requests_downloader_stops_past_the_limit(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setattr(requests, "get", lambda url, stream, timeout, headers: FakeReply(body=b"abcdef"))
	with pytest.raises(graph.DownloadTooLarge):
		graph.requests_downloader("https://cdn/x.png", 3, 5)


def test_requests_downloader_http_error_is_a_graph_error(monkeypatch: pytest.MonkeyPatch) -> None:
	reply = FakeReply(404, error=requests.HTTPError("404 for https://cdn/x.png?sig=secret"))
	monkeypatch.setattr(requests, "get", lambda url, stream, timeout, headers: reply)
	with pytest.raises(GraphError, match=r"Could not download the attachment \(HTTPError\)"):
		graph.requests_downloader("https://cdn/x.png", 3, 5)


# WhatsApp Cloud API

PHONE_ID = "106540352242922"
WA_ID = "16505551234"
WABA_ID = "102290129340398"


def whatsapp_sent(wamid: str = "wamid.HBgL") -> Response:
	return Response(
		200,
		{"messaging_product": "whatsapp", "contacts": [{"input": WA_ID, "wa_id": WA_ID}], "messages": [{"id": wamid}]},
	)


def test_whatsapp_text_request_and_result() -> None:
	transport = Recorder(whatsapp_sent())
	client = GraphClient(transport=transport)
	result = client.send_whatsapp_text(PHONE_ID, TOKEN, WA_ID, "Hello", reply_to_mid="wamid.in")
	assert result == SendResult(recipient_id=WA_ID, message_id="wamid.HBgL")
	((method, url, params, body, _timeout),) = transport.calls
	assert (method, params) == ("POST", {"access_token": TOKEN})
	assert url == f"https://graph.facebook.com/{DEFAULT_API_VERSION}/{PHONE_ID}/messages"
	assert body == {
		"messaging_product": "whatsapp",
		"recipient_type": "individual",
		"to": WA_ID,
		"type": "text",
		"text": {"body": "Hello"},
		"context": {"message_id": "wamid.in"},
	}


def test_whatsapp_template_with_and_without_parameters() -> None:
	transport = Recorder(whatsapp_sent("wamid.1"), Response(200, {"messages": [{"id": "wamid.2"}]}))
	client = GraphClient(transport=transport)
	client.send_whatsapp_template(PHONE_ID, TOKEN, WA_ID, "order_update", "en_US", ["Ada", "#42"])
	result = client.send_whatsapp_template(PHONE_ID, TOKEN, WA_ID, "hello_world", "en_US")
	assert result == SendResult(recipient_id=WA_ID, message_id="wamid.2")
	first, second = (call[3] for call in transport.calls)
	assert first is not None and second is not None
	assert first["template"] == {
		"name": "order_update",
		"language": {"code": "en_US"},
		"components": [
			{"type": "body", "parameters": [{"type": "text", "text": "Ada"}, {"type": "text", "text": "#42"}]}
		],
	}
	assert second["type"] == "template"
	assert second["template"] == {"name": "hello_world", "language": {"code": "en_US"}}


@pytest.mark.parametrize("body", [{}, {"messages": []}, {"messages": ["x"]}, None])
def test_whatsapp_send_without_a_message_id_fails(body: object) -> None:
	with pytest.raises(GraphError, match="no message id"):
		GraphClient(transport=Recorder(Response(200, body))).send_whatsapp_text(PHONE_ID, TOKEN, WA_ID, "x")


def test_message_templates_follow_the_cursor() -> None:
	transport = Recorder(
		Response(
			200, {"data": [{"name": "a"}, "x"], "paging": {"cursors": {"after": "c1"}, "next": "https://graph/next"}}
		),
		Response(200, {"data": [{"name": "b"}], "paging": {"cursors": {"after": "c2"}}}),
	)
	assert GraphClient(transport=transport).message_templates(WABA_ID, TOKEN) == [{"name": "a"}, {"name": "b"}]
	first, second = (call[2] for call in transport.calls)
	assert first == {"fields": ",".join(graph.TEMPLATE_FIELDS), "limit": "100", "access_token": TOKEN}
	assert second["after"] == "c1"
	assert transport.calls[0][1].endswith(f"/{WABA_ID}/message_templates")


def test_message_templates_stop_on_an_odd_reply_or_a_runaway_cursor(monkeypatch: pytest.MonkeyPatch) -> None:
	assert GraphClient(transport=Recorder(Response(200, None))).message_templates(WABA_ID, TOKEN) == []
	assert GraphClient(transport=Recorder(Response(200, {"data": "x"}))).message_templates(WABA_ID, TOKEN) == []
	monkeypatch.setattr(graph, "MAX_TEMPLATE_PAGES", 2)
	endless = {"data": [{"name": "a"}], "paging": {"cursors": {"after": "c"}, "next": "https://graph/next"}}
	transport = Recorder(Response(200, endless), Response(200, endless), Response(200, endless))
	assert len(GraphClient(transport=transport).message_templates(WABA_ID, TOKEN)) == 2


def test_media_is_fetched_with_the_token_as_a_bearer_header() -> None:
	seen: list[tuple[str, dict[str, str]]] = []

	def downloader(url: str, max_bytes: int, timeout: float, headers: Mapping[str, str]) -> Download:
		seen.append((url, dict(headers)))
		return Download(b"jpg", "image/jpeg")

	transport = Recorder(Response(200, {"url": "https://lookaside/m", "mime_type": "image/jpeg"}), Response(200, {}))
	client = GraphClient(transport=transport, downloader=downloader)
	assert client.download_media("media-1", TOKEN, 10) == Download(b"jpg", "image/jpeg")
	assert seen == [("https://lookaside/m", {"Authorization": f"Bearer {TOKEN}"})]
	assert transport.calls[0][1].endswith("/media-1")
	with pytest.raises(GraphError, match="no URL"):
		client.download_media("media-2", TOKEN, 10)
