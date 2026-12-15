# SPDX-License-Identifier: AGPL-3.0-or-later
import re

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import get_url

API_VERSION = re.compile(r"^v\d+\.\d+$")
WEBHOOK_PATH = "/api/method/meta_messaging.webhook.receive"


class MetaMessagingSettings(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		api_version: DF.Data
		app_secret: DF.Password | None
		create_leads: DF.Check
		download_attachments: DF.Check
		enabled: DF.Check
		fetch_profiles: DF.Check
		human_agent_replies: DF.Check
		keep_events_days: DF.Int
		lead_source: DF.Link | None
		max_attachment_mb: DF.Int
		verify_token: DF.Password | None
	# end: auto-generated types

	@property
	def webhook_url(self) -> str:
		"""This site's own callback URL for the Meta app (a virtual field: never stored, so it follows the
		site's host name)."""
		return get_url(WEBHOOK_PATH)

	@webhook_url.setter
	def webhook_url(self, _value: object) -> None:
		"""The desk posts the whole form back, this field included: what it sends is ignored."""

	def validate(self) -> None:
		if not API_VERSION.match(self.api_version or ""):
			frappe.throw(_("Graph API Version looks like v27.0"))
