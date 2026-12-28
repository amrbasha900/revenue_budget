frappe.ui.form.on("Item Cost Plan", {
	company(frm) {
		// Left empty, the first save fills it from the settings of the new company.
		if (frm.is_new()) frm.set_value("material_price_list", "");
	},
	refresh(frm) {
		const base = "revenue_budget.revenue_budget.doctype.item_cost_plan.item_cost_plan.";
		frm.add_custom_button(__("Download Template"), () => window.open(`/api/method/${base}download_template`));
		if (frm.doc.docstatus === 0 && !frm.is_new()) {
			frm.add_custom_button(__("Import Cost File"), () => {
				const call = () =>
					frm.call({ doc: frm.doc, method: "import_file", freeze: true }).then((r) => {
						const out = r.message || {};
						frappe.show_alert(
							out.unchanged
								? __("Same content as before. Nothing changed.")
								: __("{0} totals and {1} shares imported.", [out.totals, out.shares])
						);
						frm.reload_doc();
					});
				return frm.is_dirty() ? frm.save().then(call) : call();
			}).addClass("btn-primary");
		}
		if (frm.doc.docstatus === 1 && frm.doc.plan_status === "Active") {
			frm.add_custom_button(__("Create Revision"), () =>
				frappe.prompt({ fieldname: "reason", label: __("Revision Reason"), fieldtype: "Small Text", reqd: 1 }, (values) =>
					frappe.call({ method: `${base}create_revision`, args: { name: frm.doc.name, reason: values.reason } }).then((r) =>
						frappe.set_route("Form", "Item Cost Plan", r.message)
					)
				)
			);
		}
		if (frm.doc.issues_count) {
			const lines = (frm.doc.totals || [])
				.filter((row) => row.exception)
				.map((row) => `<br>${frappe.utils.escape_html(`${row.line_id}: ${row.exception}`)}`);
			frm.dashboard.set_headline(
				__("{0} exceptions. Open the totals and item rows to see them.", [frm.doc.issues_count]) + lines.join("")
			);
		}
	},
});

frappe.ui.form.on("Item Cost Plan Item", {
	// A quantity typed by hand is kept; otherwise it follows the cost file or the sales.
	production_qty(frm, cdt, cdn) {
		frappe.model.set_value(cdt, cdn, "production_qty_source", "Manual");
	},
});
