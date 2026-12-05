// SPDX-License-Identifier: AGPL-3.0-or-later
frappe.ui.form.on("Meta Webhook Event", {
	refresh(frm) {
		if (frm.doc.status !== "Failed" || !frappe.user.has_role("System Manager")) return;
		frm.add_custom_button(__("Retry"), () =>
			frm.call("retry").then((r) => {
				frappe.show_alert({
					message: __("Event is now {0}", [__(r.message)]),
					indicator: r.message === "Processed" ? "green" : "orange",
				});
				frm.reload_doc();
			}),
		);
	},
});
