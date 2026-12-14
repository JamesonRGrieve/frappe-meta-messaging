// SPDX-License-Identifier: AGPL-3.0-or-later
// One status indicator from Enabled, instead of a second Enabled column beside it. The title says which Page it
// is, so the random ID column and its filter are hidden.
frappe.listview_settings["Meta Channel"] = {
	hide_name_column: true,
	hide_name_filter: true,
	add_fields: ["enabled"],
	/**
	 * Enabled or Disabled as the row's indicator, filtering the list to that state when clicked.
	 * @param {FrappeDoc & { enabled?: 0 | 1 }} doc a Meta Channel row
	 * @returns {[string, string, string]} label, colour and filter
	 */
	get_indicator(doc) {
		return doc.enabled ? [__("Enabled"), "green", "enabled,=,1"] : [__("Disabled"), "gray", "enabled,=,0"];
	},
};
