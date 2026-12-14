# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Messenger webhook: ``/api/method/meta_messaging.webhook.receive``.

GET answers Meta's subscription handshake. POST checks the event's signature against the App Secret
over the raw body, stores the body as a Meta Webhook Event and queues it, then answers at once: Meta
wants a 200 within seconds and retries (then disables the webhook) otherwise. Processing is idempotent
by message id, so Meta's retries and the scheduler's re-runs never duplicate a message."""

from __future__ import annotations

from werkzeug.wrappers import Response

import frappe
from meta_messaging.common import WEBHOOK_EVENT, settings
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
	if not config.enabled:
		return _text(ACK_BODY)

	event = frappe.get_doc({"doctype": WEBHOOK_EVENT, "payload": body.decode("utf-8")})
	event.insert(ignore_permissions=True)
	frappe.enqueue(
		"meta_messaging.inbound.process_event",
		queue="short",
		job_id=f"meta_messaging::{event.name}",
		deduplicate=True,
		enqueue_after_commit=True,
		event_name=event.name,
	)
	return _text(ACK_BODY)
