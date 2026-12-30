frappe.ui.form.on("Customer Revenue Budget", {
	refresh(frm) {
		if (
			!frm.is_new() && frm.doc.docstatus === 0 &&
			[frm.doc.owner, frm.doc.modified_by].includes(frappe.session.user)
		) {
			frm.set_intro(
				__("Ask a different user with Submit permission to approve this sales plan."),
				"orange"
			);
		}
		if (frm.doc.docstatus === 1 && frm.doc.budget_status === "Active") {
			frm.add_custom_button(__("Request Change"), () =>
				frappe.new_doc("Revenue Budget Change Request", { budget: frm.doc.name })
			);
		}
	},
	company(frm) {
		if (frm.doc.company && !frm.doc.currency)
			frappe.db
				.get_value("Company", frm.doc.company, "default_currency")
				.then((x) => frm.set_value("currency", x.message.default_currency));
		prefill_is_export(frm);
	},
	customer(frm) {
		prefill_is_export(frm);
	},
});

// A new budget starts with the channel of the customer's latest budget.
function prefill_is_export(frm) {
	if (!frm.is_new() || !frm.doc.company || !frm.doc.customer) return;
	frappe.call({
		method: "revenue_budget.revenue_budget.doctype.customer_revenue_budget.customer_revenue_budget.default_is_export",
		args: { company: frm.doc.company, customer: frm.doc.customer },
		callback(r) {
			if (r.message && r.message.found) frm.set_value("is_export", r.message.is_export);
		},
	});
}

frappe.ui.form.on("Revenue Budget Item", {
	item_code(frm, cdt, cdn) {
		const r = locals[cdt][cdn];
		if (!r.item_code) return;
		frappe.db.get_value("Item", r.item_code, ["item_name", "item_group", "brand", "stock_uom"]).then((x) => {
			const i = x.message || {};
			["item_name", "item_group", "brand"].forEach((k) => frappe.model.set_value(cdt, cdn, k, i[k]));
			frappe.model.set_value(cdt, cdn, "uom", i.stock_uom);
		});
	},
	discount_mode(frm, cdt, cdn) {
		const r = locals[cdt][cdn];
		if (r.discount_mode !== "Unit Amount") frappe.model.set_value(cdt, cdn, "discount_unit_amount", 0);
	},
});
