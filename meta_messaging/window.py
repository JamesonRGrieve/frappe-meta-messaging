# SPDX-License-Identifier: AGPL-3.0-or-later
"""Messenger's messaging windows (pure, no Frappe).

Meta (Messenger Platform → Policy Overview): a Page may send a standard (``RESPONSE``) message to a
person only within 24 hours of that person's last message to it. Outside it a message needs a tag. The
one this app sends is ``HUMAN_AGENT``: a person on staff answering, for 7 days after the person's last
message, and only from a Meta app granted the Human Agent permission (Meta Messaging Settings → Human
Agent Replies says so). Past the window that applies, the app refuses instead of letting the Graph API
reject the send."""

from __future__ import annotations

from datetime import datetime, timedelta

STANDARD_WINDOW = timedelta(hours=24)
HUMAN_AGENT_WINDOW = timedelta(days=7)
# What send_mode answers: a standard reply, or one tagged as a human agent's.
RESPONSE = "RESPONSE"
HUMAN_AGENT = "HUMAN_AGENT"


def window_closes_at(last_inbound_at: datetime | None, human_agent: bool = False) -> datetime | None:
	"""When replies stop: 24 hours after the person's last message, or 7 days with human agent replies on."""
	if last_inbound_at is None:
		return None
	return last_inbound_at + (HUMAN_AGENT_WINDOW if human_agent else STANDARD_WINDOW)


def send_mode(last_inbound_at: datetime | None, now: datetime, human_agent: bool = False) -> str | None:
	"""How a reply goes out now: ``RESPONSE`` inside 24 hours, ``HUMAN_AGENT`` after that and inside 7 days
	when human agent replies are on, else None (no reply can be sent)."""
	if last_inbound_at is None:
		return None
	if now < last_inbound_at + STANDARD_WINDOW:
		return RESPONSE
	if human_agent and now < last_inbound_at + HUMAN_AGENT_WINDOW:
		return HUMAN_AGENT
	return None
