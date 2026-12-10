# SPDX-License-Identifier: AGPL-3.0-or-later
import frappe
from frappe import _
from frappe.model.document import Document

from meta_messaging.common import COMMUNICATION, unknown_name


class MetaConversation(Document):
	def validate(self):
		# The list, the form and every link show this as the title: never the random name or the bare PSID.
		if not self.participant_name:
			self.participant_name = unknown_name(self.participant_id)
		if bool(self.reference_doctype) != bool(self.reference_name):
			frappe.throw(_("Choose both a lead or deal type and the record"))
		# A person relinking needs write on the target; the webhook job links new leads itself.
		if self.reference_name and not self.flags.ignore_permissions:
			if not frappe.has_permission(self.reference_doctype, "write", self.reference_name):
				frappe.throw(
					_("Not permitted to link this conversation to {0}").format(self.reference_name),
					frappe.PermissionError,
				)

	def on_update(self):
		"""Relinking a conversation moves its messages to the new lead or deal's timeline."""
		before = self.get_doc_before_save()
		if not before:
			return
		if (before.reference_doctype, before.reference_name) != (self.reference_doctype, self.reference_name):
			frappe.db.set_value(
				COMMUNICATION,
				{"meta_conversation": self.name},
				{"reference_doctype": self.reference_doctype, "reference_name": self.reference_name},
				update_modified=False,
			)


def on_doctype_update():
	frappe.db.add_unique(
		"Meta Conversation", ["channel", "participant_id"], constraint_name="unique_channel_participant"
	)
