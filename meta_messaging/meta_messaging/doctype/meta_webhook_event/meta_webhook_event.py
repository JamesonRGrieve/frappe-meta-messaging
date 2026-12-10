# SPDX-License-Identifier: AGPL-3.0-or-later
import json

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import now_datetime

from meta_messaging.common import CHANNEL
from meta_messaging.events import summary
from meta_messaging.inbound import retry_failed

TITLE_CHARS = 140
TIME_FORMAT = "%Y-%m-%d %H:%M:%S"


def page_label(page_id: str) -> str:
	return frappe.db.get_value(CHANNEL, {"page_id": page_id}, "title") or page_id


def event_title(payload: str | None, received) -> str:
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
	def before_insert(self):
		self.title = event_title(self.payload, now_datetime())

	@frappe.whitelist()
	def retry(self) -> str:
		"""Form button: retry a Failed event. System Manager only."""
		frappe.only_for("System Manager")
		return retry_failed(self.name)
