# SPDX-License-Identifier: AGPL-3.0-or-later
"""meta_messaging's custom fields on core doctypes, as types: one TYPE_CHECKING subclass per doctype, declaring only
the `meta_` fields of `fixtures/custom_field.json`. Nothing here exists at run time; a document is cast to its class
(`cast("MetaCommunication", doc)`). tests/test_core_fields.py keeps the classes and the fixtures in step."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
	from frappe.core.doctype.communication.communication import Communication
	from frappe.types import DF

	class MetaCommunication(Communication):
		meta_conversation: DF.Link | None
		meta_message_id: DF.Data | None
