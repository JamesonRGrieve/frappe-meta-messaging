# SPDX-License-Identifier: AGPL-3.0-or-later
"""Names and lookups shared by the webhook, inbound and outbound sides."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

import frappe
from meta_messaging.graph import GraphClient

if TYPE_CHECKING:
	from meta_messaging.meta_messaging.doctype.meta_messaging_settings.meta_messaging_settings import (
		MetaMessagingSettings,
	)

SETTINGS = "Meta Messaging Settings"
CHANNEL = "Meta Channel"
LEAD = "CRM Lead"
DEAL = "CRM Deal"
LEAD_SOURCE = "Facebook Messenger"
INSTAGRAM_LEAD_SOURCE = "Instagram"
WHATSAPP_LEAD_SOURCE = "WhatsApp"
WHATSAPP_TEMPLATE = "Meta WhatsApp Template"
# Where a conversation happens (Conversation.platform). A Messenger channel (a Page) carries Messenger through its
# Page ID and Instagram through its linked Instagram account ID; a WhatsApp channel is one business phone number.
MESSENGER = "Messenger"
INSTAGRAM = "Instagram"
WHATSAPP = "WhatsApp"
# A Page with no name entered, and a WhatsApp number likewise, are shown by the end of their ID.
UNNAMED_PAGE = "Page {0}"
UNNAMED_NUMBER = "Number {0}"
ID_TAIL_CHARS = 4

# Tests swap the HTTP transport for a recorded one (see tests in the doctype folders).
_graph_client: GraphClient | None = None


def settings() -> MetaMessagingSettings:
	return cast("MetaMessagingSettings", frappe.get_cached_doc(SETTINGS))


def graph() -> GraphClient:
	if _graph_client is not None:
		return _graph_client
	return GraphClient(api_version=settings().api_version)


def set_graph_client(client: GraphClient | None) -> None:
	global _graph_client
	_graph_client = client


def channel_token(channel: str) -> str:
	token = frappe.get_doc(CHANNEL, channel).get_password("access_token", raise_exception=False)
	if not token:
		frappe.throw(frappe._("Meta Channel {0} has no access token").format(channel))
	return token
