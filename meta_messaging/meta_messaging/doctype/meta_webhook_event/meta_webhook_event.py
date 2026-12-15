# SPDX-License-Identifier: AGPL-3.0-or-later
import json
from datetime import datetime

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import now_datetime
from meta_messaging.common import CHANNEL
from meta_messaging.events import summary
from meta_messaging.inbound import retry_failed

TITLE_CHARS = 140
TIME_FORMAT = "%Y-%m-%d %H:%M:%S"


def page_label(account_id: str) -> str:
	"""The channel an entry's ID names (a Page ID, a WhatsApp Phone Number ID or an Instagram account ID), else the ID
	itself."""
	return str(
		frappe.db.get_value(CHANNEL, {"page_id": account_id}, "title")
		or frappe.db.get_value(CHANNEL, {"instagram_account_id": account_id}, "title")
		or account_id
	)


def event_title(payload: str | None, received: datetime) -> str:
	"""The event's label, "<object/event kinds> · <Page> · <received>": e.g. "page/message · Northwind Outdoor
	(Messenger) · 2026-12-10 20:41:26". A payload that isn't JSON still gets one."""
	try:
		parsed = json.loads(payload or "")
	except ValueError:
		parsed = None
	kind, pages, kinds = summary(parsed)
	what = "/".join(part for part in (kind, ", ".join(kinds)) if part) or _("unreadable")
	page = ", ".join(page_label(page_id) for page_id in pages) or _("no Page")
	return f"{what} · {page} · {received.strftime(TIME_FORMAT)}"[:TITLE_CHARS]


class MetaWebhookEvent(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		attempts: DF.Int
		error: DF.SmallText | None
		payload: DF.LongText | None
		processed_at: DF.Datetime | None
		status: DF.Literal["Pending", "Processed", "Failed"]
		title: DF.Data | None
	# end: auto-generated types

	def before_insert(self) -> None:
		self.title = event_title(self.payload, now_datetime())

	@frappe.whitelist()
	def retry(self) -> str:
		"""Form button: retry a Failed event. System Manager only."""
		frappe.only_for("System Manager")
		return retry_failed(self.name)
