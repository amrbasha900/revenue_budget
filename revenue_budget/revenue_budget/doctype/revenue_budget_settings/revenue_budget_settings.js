frappe.ui.form.on("Revenue Budget Settings", {
	setup(frm) {
		const buying = () => ({ filters: { enabled: 1, buying: 1 } });
		frm.set_query("material_price_list", buying);
		frm.set_query("material_price_list", "companies", buying);
	},
});
