// SPDX-License-Identifier: AGPL-3.0-or-later
// Unread conversations stand out in the list; the person's name is the row's title (title_field).
frappe.listview_settings["Meta Conversation"] = {
	add_fields: ["unread", "participant_name"],
	get_indicator(doc) {
		return doc.unread ? [__("Unread"), "orange", "unread,=,1"] : [__("Read"), "gray", "unread,=,0"];
	},
};
