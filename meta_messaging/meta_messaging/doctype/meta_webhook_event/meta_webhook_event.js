// SPDX-License-Identifier: AGPL-3.0-or-later
frappe.ui.form.on("Meta Webhook Event", {
	/**
	 * A Failed event gets a Retry button for System Managers; the result shows as an alert and the form reloads.
	 * @param {FrappeForm<FrappeDoc & { status?: string }>} frm the Meta Webhook Event form
	 */
	refresh(frm) {
		if (frm.doc.status !== "Failed" || !frappe.user.has_role("System Manager")) return;
		frm.add_custom_button(__("Retry"), () =>
			frm.call("retry").then(/** @param {FrappeCallResult<string>} r the event's new status */ (r) => {
				frappe.show_alert({
					message: __("Event is now {0}", [__(r.message)]),
					indicator: r.message === "Processed" ? "green" : "orange",
				});
				frm.reload_doc();
			}),
		);
	},
});
