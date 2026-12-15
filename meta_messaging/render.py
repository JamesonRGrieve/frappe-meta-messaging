# SPDX-License-Identifier: AGPL-3.0-or-later
"""Message text and conversation threads as HTML (pure, no Frappe).

Everything a person typed is escaped. Braces are escaped too: the CRM's dialog HTML field fills
``{{ field }}`` placeholders from the dialog's data before it sanitizes, so a customer's ``{{`` must
not reach it as a placeholder."""

from __future__ import annotations

import html
from dataclasses import dataclass
from datetime import datetime

from meta_messaging.events import Attachment

# Attachment types with no file to keep: shown as a label instead.
LABELS = {
	"sticker": "Sticker",
	"fallback": "Shared link",
	"template": "Template",
	"post": "Shared post",
	"ig_post": "Shared post",
	"reel": "Shared reel",
	"ig_reel": "Shared reel",
	"appointment_booking": "Appointment booking",
}


def escape(text: str) -> str:
	return html.escape(text, quote=True).replace("{", "&#123;").replace("}", "&#125;")


def _paragraphs(text: str) -> str:
	return "<br>".join(escape(line) for line in text.splitlines())


def attachment_label(attachment: Attachment) -> str:
	return LABELS.get(attachment.type, attachment.type.replace("_", " ").capitalize())


def attachment_summary(attachments: tuple[Attachment, ...]) -> str:
	"""Plain text for a message with no text: "[Image]", "[Image, Sticker]"."""
	return f"[{', '.join(attachment_label(a) for a in attachments)}]" if attachments else ""


def message_html(text: str | None, attachments: tuple[Attachment, ...], file_urls: tuple[str, ...] = ()) -> str:
	"""A message's body for its Communication: the text, then one line per attachment (a link to the
	stored file when there is one, else its label)."""
	parts = [f"<p>{_paragraphs(text)}</p>"] if text else []
	for index, attachment in enumerate(attachments):
		url = file_urls[index] if index < len(file_urls) else None
		label = escape(attachment_label(attachment))
		if url:
			parts.append(f'<p><a href="{escape(url)}" target="_blank" rel="noopener noreferrer">{label}</a></p>')
		else:
			parts.append(f"<p>[{label}]</p>")
	return "".join(parts) or "<p>[Empty message]</p>"


@dataclass(frozen=True)
class ThreadLine:
	received: bool
	who: str
	at: datetime
	html: str  # already escaped (a Communication's content, written by message_html)
	read: bool = False


def thread_html(
	lines: list[ThreadLine],
	window_open: bool,
	closes_at: datetime | None,
	human_agent: bool = False,
	templates: bool = False,
) -> str:
	"""A conversation, oldest first, with the reply window's state under it (7 days with human agent replies on;
	on WhatsApp, ``templates``, an approved template can still be sent once it closes)."""
	rows = []
	for line in lines:
		side = "text-ink-gray-9" if line.received else "text-ink-gray-6"
		status = " · Read" if line.read and not line.received else ""
		rows.append(
			f'<div class="mb-3"><div class="text-xs {side}"><b>{escape(line.who)}</b> · '
			f"{escape(line.at.strftime('%Y-%m-%d %H:%M'))}{status}</div><div>{line.html}</div></div>"
		)
	if window_open and closes_at:
		note = f"You can reply until {escape(closes_at.strftime('%Y-%m-%d %H:%M'))}."
	elif templates:
		note = "The 24-hour window is closed: only an approved WhatsApp template can be sent."
	elif human_agent:
		note = "The 7-day human agent reply window is closed. They have to message the Page again first."
	else:
		note = "The 24-hour reply window is closed. They have to message the Page again first."
	body = "".join(rows) or "<p>No messages yet.</p>"
	return f'{body}<p class="text-xs text-ink-gray-5">{note}</p>'
