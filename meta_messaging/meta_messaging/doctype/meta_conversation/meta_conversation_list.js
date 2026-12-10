// SPDX-License-Identifier: AGPL-3.0-or-later
// Unread conversations stand out in the list; the person's name is the row's title (title_field), so the random ID
// column and its filter are hidden.
frappe.listview_settings["Meta Conversation"] = {
	hide_name_column: true,
	hide_name_filter: true,
	add_fields: ["unread", "participant_name"],
	get_indicator(doc) {
		return doc.unread ? [__("Unread"), "orange", "unread,=,1"] : [__("Read"), "gray", "unread,=,0"];
	},
};
