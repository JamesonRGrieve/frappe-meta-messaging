// SPDX-License-Identifier: AGPL-3.0-or-later
frappe.ui.form.on("Meta Channel", {
	/**
	 * A saved WhatsApp channel gets a Sync Templates button for System Managers: it fetches the account's approved
	 * templates now (they also sync daily), keeping each template's Parameter Fields.
	 * @param {FrappeForm<FrappeDoc & { platform?: string }>} frm the Meta Channel form
	 */
	refresh(frm) {
		if (frm.is_new() || frm.doc.platform !== "WhatsApp" || !frappe.user.has_role("System Manager")) return;
		frm.add_custom_button(__("Sync Templates"), () =>
			frm.call("sync_templates").then(/** @param {FrappeCallResult<number>} r how many templates there are */ (r) => {
				frappe.show_alert({ message: __("{0} approved templates", [r.message]), indicator: "green" });
				frm.reload_doc();
			}),
		);
	},
});
