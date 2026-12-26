frappe.ui.form.on("Revenue Budget Import", {
	refresh(frm) {
		frm.add_custom_button(__("Download Template"), () =>
			window.open("/api/method/revenue_budget.revenue_budget.doctype.revenue_budget_import.revenue_budget_import.download_template")
		);
		if (frm.is_new() || frm.doc.status === "Applied") return;
		frm.add_custom_button(__("Preview"), () => run(frm, "preview")).addClass("btn-primary");
		if (frm.doc.status === "Previewed" && !frm.doc.errors_count && frm.doc.customers_count) {
			frm.add_custom_button(__("Apply"), () =>
				frappe.confirm(__("Create or refresh {0} draft budgets?", [frm.doc.customers_count]), () => run(frm, "apply"))
			);
		}
		if (frm.doc.errors_count) {
			frm.dashboard.set_headline(__("{0} problems found. Nothing will be imported until they are fixed.", [frm.doc.errors_count]));
		} else if (frm.doc.skipped_count) {
			frm.dashboard.set_headline(__("{0} source budgets are outside your permission and are not copied.", [frm.doc.skipped_count]));
		}
	},
});

function run(frm, method) {
	const call = () =>
		frm.call({ doc: frm.doc, method, freeze: true, freeze_message: __("Working...") }).then(() => frm.reload_doc());
	return frm.is_dirty() ? frm.save().then(call) : call();
}
