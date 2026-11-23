# SPDX-License-Identifier: AGPL-3.0-or-later
"""Messenger's standard messaging window (pure, no Frappe).

Meta (Messenger Platform → Policy Overview): a Page may send a standard (``RESPONSE``) message to a
person only within 24 hours of that person's last message to it. Outside it a message needs a tag
(e.g. Human Agent, 7 days), which this app doesn't send yet, so it refuses instead of letting the Graph
API reject the send."""

from __future__ import annotations

from datetime import datetime, timedelta

STANDARD_WINDOW = timedelta(hours=24)


def window_closes_at(last_inbound_at: datetime | None) -> datetime | None:
	if last_inbound_at is None:
		return None
	return last_inbound_at + STANDARD_WINDOW


def can_reply(last_inbound_at: datetime | None, now: datetime) -> bool:
	"""True while the person's last message is less than 24 hours old. Never written to = closed."""
	closes = window_closes_at(last_inbound_at)
	return closes is not None and now < closes
