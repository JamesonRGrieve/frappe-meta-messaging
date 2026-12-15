# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Messenger webhook: ``/api/method/meta_messaging.webhook.receive``.

GET answers Meta's subscription handshake. POST checks the event's signature against the App Secret
over the raw body, stores the body as a conversations Inbound Event for the Meta Channel doctype and queues
it (``conversations.inbound.store_event``), then answers at once: Meta wants a 200 within seconds and
retries (then disables the webhook) otherwise. Processing is idempotent by message id, so Meta's retries
and the scheduler's re-runs never duplicate a message. While Meta Messaging or the inbox is turned off, a
signed event is acknowledged and dropped."""

from __future__ import annotations

from werkzeug.wrappers import Response

import frappe
from conversations import inbound
from conversations.common import settings as inbox_settings
from meta_messaging.common import CHANNEL, settings
from meta_messaging.signature import is_valid_signature, subscription_challenge

SIGNATURE_HEADER = "X-Hub-Signature-256"
ACK_BODY = "EVENT_RECEIVED"
FORBIDDEN = 403


def _text(body: str, status: int = 200) -> Response:
	return Response(body, status=status, mimetype="text/plain")


@frappe.whitelist(allow_guest=True, methods=["GET", "POST"])
def receive() -> Response:
	config = settings()
	if frappe.request.method == "GET":
		args = frappe.request.args
		challenge = subscription_challenge(
			config.get_password("verify_token", raise_exception=False),
			args.get("hub.mode"),
			args.get("hub.verify_token"),
			args.get("hub.challenge"),
		)
		return _text(challenge) if challenge is not None else _text("Forbidden", FORBIDDEN)

	body = frappe.request.get_data()
	secret = config.get_password("app_secret", raise_exception=False)
	if not is_valid_signature(secret, body, frappe.request.headers.get(SIGNATURE_HEADER)):
		return _text("Forbidden", FORBIDDEN)
	if config.enabled and inbox_settings().enabled:
		inbound.store_event(CHANNEL, body.decode("utf-8"))
	return _text(ACK_BODY)
