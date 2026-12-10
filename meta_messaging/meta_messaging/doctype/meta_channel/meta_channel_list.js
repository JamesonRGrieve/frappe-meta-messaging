// SPDX-License-Identifier: AGPL-3.0-or-later
// One status indicator from Enabled, instead of a second Enabled column beside it.
frappe.listview_settings["Meta Channel"] = {
	add_fields: ["enabled"],
	get_indicator(doc) {
		return doc.enabled ? [__("Enabled"), "green", "enabled,=,1"] : [__("Disabled"), "gray", "enabled,=,0"];
	},
};
