# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Graph client against a recording transport that answers with the documented response shapes."""

import pytest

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
