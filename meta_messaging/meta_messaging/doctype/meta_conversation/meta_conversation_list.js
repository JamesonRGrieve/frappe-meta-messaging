// SPDX-License-Identifier: AGPL-3.0-or-later
// Unread conversations stand out in the list; the person's name is the row's title (title_field), so the random ID
// column and its filter are hidden.
frappe.listview_settings["Meta Conversation"] = {
	hide_name_column: true,
	hide_name_filter: true,
	add_fields: ["unread", "participant_name"],
	/**
	 * Unread or Read as the row's indicator, filtering the list to that state when clicked.
	 * @param {FrappeDoc & { unread?: 0 | 1 }} doc a Meta Conversation row
	 * @returns {[string, string, string]} label, colour and filter
	 */
	get_indicator(doc) {
		return doc.unread ? [__("Unread"), "orange", "unread,=,1"] : [__("Read"), "gray", "unread,=,0"];
	},
};
