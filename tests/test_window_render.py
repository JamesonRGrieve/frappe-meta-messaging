# SPDX-License-Identifier: AGPL-3.0-or-later
from datetime import datetime, timedelta

from meta_messaging.events import Attachment
from meta_messaging.render import attachment_label
from meta_messaging.window import HUMAN_AGENT, RESPONSE, send_mode, window_closes_at

NOW = datetime(2026, 11, 23, 12, 0, 0)


def test_window_open_just_inside_24_hours() -> None:
	assert send_mode(NOW - timedelta(hours=23, minutes=59), NOW) == RESPONSE
	assert send_mode(NOW - timedelta(hours=23, minutes=59), NOW, human_agent=True) == RESPONSE


def test_window_closed_at_exactly_24_hours_and_after() -> None:
	assert send_mode(NOW - timedelta(hours=24), NOW) is None
	assert send_mode(NOW - timedelta(days=3), NOW) is None


def test_window_closed_when_never_written_to() -> None:
	assert send_mode(None, NOW) is None
	assert send_mode(None, NOW, human_agent=True) is None
	assert window_closes_at(None) is None
	assert window_closes_at(None, human_agent=True) is None


def test_human_agent_tag_after_24_hours_until_7_days() -> None:
	assert send_mode(NOW - timedelta(hours=24), NOW, human_agent=True) == HUMAN_AGENT
	assert send_mode(NOW - timedelta(days=6, hours=23, minutes=59), NOW, human_agent=True) == HUMAN_AGENT
	assert send_mode(NOW - timedelta(days=7), NOW, human_agent=True) is None


def test_window_closes_after_24_hours_or_7_days() -> None:
	assert window_closes_at(NOW) == NOW + timedelta(hours=24)
	assert window_closes_at(NOW, human_agent=True) == NOW + timedelta(days=7)


def test_attachment_labels() -> None:
	assert attachment_label(Attachment(type="ig_reel")) == "Shared reel"
	assert attachment_label(Attachment(type="voice_note")) == "Voice note"
