# SPDX-License-Identifier: AGPL-3.0-or-later
"""Names and lookups shared by the webhook, inbound and outbound sides."""

from __future__ import annotations

from typing import Any

import frappe

from meta_messaging.graph import GraphClient

SETTINGS = "Meta Messaging Settings"
CHANNEL = "Meta Channel"
CONVERSATION = "Meta Conversation"
WEBHOOK_EVENT = "Meta Webhook Event"
COMMUNICATION = "Communication"
LEAD = "CRM Lead"
DEAL = "CRM Deal"
CHAT_MEDIUM = "Chat"
NOTIFICATION_TYPE = "Messenger"
LEAD_SOURCE = "Facebook Messenger"
SALES_ROLES = ("System Manager", "Sales Manager", "Sales User")
REALTIME_EVENT = "meta_messaging_message"
PREVIEW_CHARS = 140
BYTES_PER_MB = 1024 * 1024
# A person whose name Meta withholds, and a Page with no name entered, are shown by the end of their ID.
UNKNOWN_NAME = "Messenger contact {0}"
UNNAMED_PAGE = "Page {0}"
ID_TAIL_CHARS = 4


def unknown_name(psid: str) -> str:
	return UNKNOWN_NAME.format(psid[-ID_TAIL_CHARS:])


# Tests swap the HTTP transport for a recorded one (see tests in the doctype folders).
_graph_client: GraphClient | None = None


def settings() -> Any:
	return frappe.get_cached_doc(SETTINGS)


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
		frappe.throw(frappe._("Meta Channel {0} has no Page access token").format(channel))
	return token
