# SPDX-License-Identifier: AGPL-3.0-or-later
from datetime import datetime, timedelta

from meta_messaging.events import Attachment
from meta_messaging.render import ThreadLine, escape, message_html, thread_html
from meta_messaging.window import can_reply, window_closes_at

NOW = datetime(2026, 11, 23, 12, 0, 0)


def test_window_open_just_inside_24_hours() -> None:
	assert can_reply(NOW - timedelta(hours=23, minutes=59), NOW)


def test_window_closed_at_exactly_24_hours_and_after() -> None:
	assert not can_reply(NOW - timedelta(hours=24), NOW)
	assert not can_reply(NOW - timedelta(days=3), NOW)


def test_window_closed_when_never_written_to() -> None:
	assert not can_reply(None, NOW)
	assert window_closes_at(None) is None


def test_escape_neutralises_markup_and_placeholders() -> None:
	assert escape('<img src=x onerror="a()">{{ doc.name }}') == (
		"&lt;img src=x onerror=&quot;a()&quot;&gt;&#123;&#123; doc.name &#125;&#125;"
	)


def test_message_html_text_lines_and_attachments() -> None:
	body = message_html(
		"line one\n<b>two</b>",
		(Attachment(type="image", url="https://cdn/x.jpg"), Attachment(type="sticker")),
		("/private/files/x.jpg",),
	)
	assert body == (
		"<p>line one<br>&lt;b&gt;two&lt;/b&gt;</p>"
		'<p><a href="/private/files/x.jpg" target="_blank" rel="noopener noreferrer">Image</a></p>'
		"<p>[Sticker]</p>"
	)


def test_message_html_never_empty() -> None:
	assert message_html(None, ()) == "<p>[Empty message]</p>"


def test_thread_html_orders_marks_read_and_notes_window() -> None:
	lines = [
		ThreadLine(received=True, who="Ada <script>", at=NOW - timedelta(hours=2), html="<p>hi</p>"),
		ThreadLine(received=False, who="Sales", at=NOW - timedelta(hours=1), html="<p>hello</p>", read=True),
	]
	out = thread_html(lines, window_open=True, closes_at=NOW + timedelta(hours=22))
	assert out.index("hi") < out.index("hello")
	assert "Ada &lt;script&gt;" in out
	assert "Read" in out
	assert "You can reply until 2026-11-24 10:00." in out


def test_thread_html_closed_window() -> None:
	assert "reply window is closed" in thread_html([], window_open=False, closes_at=None)
