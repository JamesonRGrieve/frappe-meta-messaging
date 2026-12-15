# SPDX-License-Identifier: AGPL-3.0-or-later
from frappe.model.document import Document


class MetaWhatsAppTemplate(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		body: DF.SmallText | None
		category: DF.Data | None
		language: DF.Data
		parameter_count: DF.Int
		parameter_fields: DF.Data | None
		parent: DF.Data
		parentfield: DF.Data
		parenttype: DF.Data
		template_name: DF.Data
	# end: auto-generated types

	def field_list(self) -> list[str]:
		"""Parameter Fields as field names, in order."""
		return [field.strip() for field in (self.parameter_fields or "").split(",") if field.strip()]
