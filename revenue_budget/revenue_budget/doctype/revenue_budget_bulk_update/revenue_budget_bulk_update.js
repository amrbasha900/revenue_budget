frappe.ui.form.on("Revenue Budget Bulk Update", {
	refresh(frm) {
		if (frm.is_new() || frm.doc.status === "Applied") return;
		frm.add_custom_button(__("Preview"), () => run(frm, "preview")).addClass("btn-primary");
		if (frm.doc.status === "Previewed" && !frm.doc.errors_count && frm.doc.budgets_count) {
			frm.add_custom_button(__("Apply"), () =>
				frappe.confirm(
					__("Apply this change to {0} budgets? Approved budgets get a new revision.", [frm.doc.budgets_count]),
					() => run(frm, "apply")
				)
			);
		}
		if (frm.doc.skipped_count) {
			frm.dashboard.set_headline(
				__("{0} matching budgets are outside your permission and will not change.", [frm.doc.skipped_count])
			);
		}
	},
});

function run(frm, method) {
	const call = () =>
		frm.call({ doc: frm.doc, method, freeze: true, freeze_message: __("Working...") }).then(() => frm.reload_doc());
	return frm.is_dirty() ? frm.save().then(call) : call();
}
