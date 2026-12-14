# SPDX-License-Identifier: AGPL-3.0-or-later
import hashlib
import hmac

from meta_messaging.signature import expected_signature, is_valid_signature, subscription_challenge

SECRET = "app-secret-for-tests"
# Meta signs the body as sent, with non-ASCII escaped: this is the raw form, not a re-serialization.
BODY = b'{"object":"page","entry":[{"id":"1","messaging":[{"message":{"text":"\\u00e4\\u00f6\\u00e5"}}]}]}'


def test_expected_signature_is_hmac_sha256_hex_with_prefix() -> None:
	digest = hmac.new(SECRET.encode(), BODY, hashlib.sha256).hexdigest()
	assert expected_signature(SECRET, BODY) == f"sha256={digest}"


def test_valid_signature_accepted() -> None:
	assert is_valid_signature(SECRET, BODY, expected_signature(SECRET, BODY))


def test_uppercase_hex_header_accepted() -> None:
	assert is_valid_signature(SECRET, BODY, expected_signature(SECRET, BODY).upper().replace("SHA256=", "sha256="))


def test_forged_body_refused() -> None:
	header = expected_signature(SECRET, BODY)
	assert not is_valid_signature(SECRET, BODY.replace(b"\\u00e4", b"x"), header)


def test_signature_over_decoded_text_differs() -> None:
	"""Signing the decoded characters (what a re-serializer produces) must not verify against Meta's."""
	decoded = BODY.decode("unicode_escape").encode()
	assert decoded != BODY
	assert not is_valid_signature(SECRET, decoded, expected_signature(SECRET, BODY))


def test_wrong_secret_refused() -> None:
	assert not is_valid_signature("other", BODY, expected_signature(SECRET, BODY))


def test_missing_secret_or_header_refused() -> None:
	header = expected_signature(SECRET, BODY)
	assert not is_valid_signature(None, BODY, header)
	assert not is_valid_signature("", BODY, header)
	assert not is_valid_signature(SECRET, BODY, None)
	assert not is_valid_signature(SECRET, BODY, header.removeprefix("sha256="))
	assert not is_valid_signature(SECRET, BODY, "sha1=" + header.removeprefix("sha256="))


def test_subscription_challenge_echoed_on_match() -> None:
	assert subscription_challenge("verify-me", "subscribe", "verify-me", "1158201444") == "1158201444"


def test_subscription_refused_on_wrong_token_mode_or_unconfigured() -> None:
	assert subscription_challenge("verify-me", "subscribe", "guess", "1") is None
	assert subscription_challenge("verify-me", "unsubscribe", "verify-me", "1") is None
	assert subscription_challenge(None, "subscribe", "verify-me", "1") is None
	assert subscription_challenge("verify-me", "subscribe", None, "1") is None
	assert subscription_challenge("verify-me", "subscribe", "verify-me", "") is None
