# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Graph client against a recording transport that answers with the documented response shapes."""

import pytest
import requests

from meta_messaging import graph
from meta_messaging.graph import DEFAULT_API_VERSION, Download, GraphClient, GraphError, Response, SendResult

PAGE = "106708345432"
PSID = "2209438295823758"
TOKEN = "page-token-secret"


class Recorder:
	def __init__(self, *responses):
		self.responses = list(responses)
		self.calls = []

	def __call__(self, method, url, params, body, timeout):
		self.calls.append((method, url, dict(params), body, timeout))
		return self.responses.pop(0)


def test_send_text_request_and_result():
	transport = Recorder(Response(200, {"recipient_id": PSID, "message_id": "m_AG5Hz2U"}))
	result = GraphClient(transport=transport).send_text(PAGE, TOKEN, PSID, "Hello, world!")
	assert result == SendResult(recipient_id=PSID, message_id="m_AG5Hz2U")
	((method, url, params, body, timeout),) = transport.calls
	assert method == "POST"
	assert url == f"https://graph.facebook.com/{DEFAULT_API_VERSION}/{PAGE}/messages"
	assert params == {"access_token": TOKEN}
	assert body == {"recipient": {"id": PSID}, "messaging_type": "RESPONSE", "message": {"text": "Hello, world!"}}
	assert timeout > 0


def test_send_reply_carries_reply_to():
	transport = Recorder(Response(200, {"recipient_id": PSID, "message_id": "m_2"}))
	GraphClient(transport=transport).send_text(PAGE, TOKEN, PSID, "yes", reply_to_mid="m_1")
	assert transport.calls[0][3]["reply_to"] == {"mid": "m_1"}


def test_send_attachment_by_url():
	transport = Recorder(Response(200, {"recipient_id": PSID, "message_id": "m_3"}))
	GraphClient(transport=transport).send_attachment_url(PAGE, TOKEN, PSID, "image", "https://x/y.jpg")
	assert transport.calls[0][3]["message"] == {
		"attachment": {"type": "image", "payload": {"url": "https://x/y.jpg", "is_reusable": True}}
	}
	with pytest.raises(ValueError):
		GraphClient(transport=Recorder()).send_attachment_url(PAGE, TOKEN, PSID, "sticker", "https://x")


def test_graph_error_carries_meta_message_and_codes_but_not_token():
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


def test_error_without_body_and_missing_message_id():
	with pytest.raises(GraphError, match="HTTP 502"):
		GraphClient(transport=Recorder(Response(502, None))).send_text(PAGE, TOKEN, PSID, "hi")
	with pytest.raises(GraphError, match="no message id"):
		GraphClient(transport=Recorder(Response(200, {"recipient_id": PSID}))).send_text(PAGE, TOKEN, PSID, "hi")


def test_user_profile_fields_and_empty_profile():
	transport = Recorder(Response(200, {"first_name": "Ada", "last_name": "Lovelace", "id": PSID}), Response(200, {}))
	client = GraphClient(api_version="v26.0", transport=transport)
	assert client.user_profile(PSID, TOKEN) == {"first_name": "Ada", "last_name": "Lovelace"}
	assert client.user_profile(PSID, TOKEN) == {}
	method, url, params, body, _ = transport.calls[0]
	assert (method, url, body) == ("GET", f"https://graph.facebook.com/v26.0/{PSID}", None)
	assert params == {"fields": "first_name,last_name", "access_token": TOKEN}


def test_download_goes_through_the_downloader():
	seen = []

	def downloader(url, max_bytes, timeout):
		seen.append((url, max_bytes))
		return Download(b"png", "image/png")

	assert GraphClient(downloader=downloader).download("https://cdn/x.png", 10) == Download(b"png", "image/png")
	assert seen == [("https://cdn/x.png", 10)]


def test_profile_that_is_not_an_object_is_empty():
	assert GraphClient(transport=Recorder(Response(200, None))).user_profile(PSID, TOKEN) == {}


# The real transports, against a stand-in for requests: Meta is never called.


class FakeReply:
	def __init__(self, status=200, body=b"", json_body=None, headers=None, error=None):
		self.status_code = status
		self.body = body
		self.json_body = json_body
		self.headers = headers or {}
		self.error = error

	def json(self):
		if self.json_body is None:
			raise ValueError("not JSON")
		return self.json_body

	def raise_for_status(self):
		if self.error:
			raise self.error

	def iter_content(self, size):
		assert size == graph.DOWNLOAD_CHUNK_BYTES
		yield from (self.body[i : i + 2] for i in range(0, len(self.body), 2))

	def __enter__(self):
		return self

	def __exit__(self, *exc):
		return False


def test_requests_transport_sends_json_and_parses_the_reply(monkeypatch):
	seen = []

	def request(method, url, params, json, timeout):
		seen.append((method, url, params, json, timeout))
		return FakeReply(200, json_body={"message_id": "m"})

	monkeypatch.setattr(requests, "request", request)
	reply = graph.requests_transport("POST", "https://graph/x", {"access_token": TOKEN}, {"a": 1}, 5)
	assert reply == Response(200, {"message_id": "m"})
	assert seen == [("POST", "https://graph/x", {"access_token": TOKEN}, {"a": 1}, 5)]


def test_requests_transport_reply_without_json(monkeypatch):
	monkeypatch.setattr(requests, "request", lambda *args, **kwargs: FakeReply(502))
	assert graph.requests_transport("GET", "https://graph/x", {}, None, 5) == Response(502, None)


def test_requests_transport_failure_hides_the_token(monkeypatch):
	def request(*args, **kwargs):
		raise requests.ConnectionError(f"https://graph/x?access_token={TOKEN}")

	monkeypatch.setattr(requests, "request", request)
	with pytest.raises(GraphError) as raised:
		graph.requests_transport("GET", "https://graph/x", {"access_token": TOKEN}, None, 5)
	assert "ConnectionError" in str(raised.value)
	assert TOKEN not in str(raised.value)


def test_requests_downloader_streams_within_the_limit(monkeypatch):
	reply = FakeReply(body=b"abcde", headers={"Content-Type": "image/png"})
	monkeypatch.setattr(requests, "get", lambda url, stream, timeout: reply)
	assert graph.requests_downloader("https://cdn/x.png", 5, 5) == Download(b"abcde", "image/png")


def test_requests_downloader_stops_past_the_limit(monkeypatch):
	monkeypatch.setattr(requests, "get", lambda url, stream, timeout: FakeReply(body=b"abcdef"))
	with pytest.raises(graph.DownloadTooLarge):
		graph.requests_downloader("https://cdn/x.png", 3, 5)


def test_requests_downloader_http_error_is_a_graph_error(monkeypatch):
	reply = FakeReply(404, error=requests.HTTPError("404 for https://cdn/x.png?sig=secret"))
	monkeypatch.setattr(requests, "get", lambda url, stream, timeout: reply)
	with pytest.raises(GraphError, match=r"Could not download the attachment \(HTTPError\)"):
		graph.requests_downloader("https://cdn/x.png", 3, 5)
