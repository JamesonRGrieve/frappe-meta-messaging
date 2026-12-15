# SPDX-License-Identifier: AGPL-3.0-or-later
"""How a Meta attachment is shown when no file is kept (pure, no Frappe). The conversations inbox renders messages
and threads; this names what Meta's attachment types are."""

from __future__ import annotations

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


def attachment_label(attachment: Attachment) -> str:
	return LABELS.get(attachment.type, attachment.type.replace("_", " ").capitalize())
