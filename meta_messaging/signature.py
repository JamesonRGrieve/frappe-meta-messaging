# SPDX-License-Identifier: AGPL-3.0-or-later
"""Meta webhook authentication (pure, no Frappe).

Meta signs every event notification with HMAC-SHA256 keyed by the App Secret and sends it as
``X-Hub-Signature-256: sha256=<lowercase hex>``. The signature covers the body exactly as sent (Meta
escapes non-ASCII as ``\\uXXXX`` before signing), so it is computed over the raw request bytes, never
over a re-serialized parse of them.

The subscription handshake is a GET carrying ``hub.mode=subscribe``, ``hub.verify_token`` and
``hub.challenge``; the challenge is echoed back only when the token matches."""

from __future__ import annotations

import hashlib
import hmac

SIGNATURE_PREFIX = "sha256="
SUBSCRIBE_MODE = "subscribe"


def expected_signature(app_secret: str, body: bytes) -> str:
	"""The header value Meta sends for ``body`` signed with ``app_secret``."""
	digest = hmac.new(app_secret.encode(), body, hashlib.sha256).hexdigest()
	return f"{SIGNATURE_PREFIX}{digest}"


def is_valid_signature(app_secret: str | None, body: bytes, header: str | None) -> bool:
	"""True only when ``header`` is Meta's signature of ``body``. A missing secret or header never
	verifies, so an unconfigured site refuses every event instead of accepting forgeries."""
	if not app_secret or not header or not header.startswith(SIGNATURE_PREFIX):
		return False
	return hmac.compare_digest(expected_signature(app_secret, body), header.strip().lower())


def subscription_challenge(
	verify_token: str | None, mode: str | None, token: str | None, challenge: str | None
) -> str | None:
	"""The challenge to echo for a valid subscription handshake, or None to refuse it."""
	if not verify_token or mode != SUBSCRIBE_MODE or token is None or not challenge:
		return None
	if not hmac.compare_digest(verify_token.encode(), token.encode()):
		return None
	return challenge
