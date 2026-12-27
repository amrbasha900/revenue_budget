frappe.query_reports["Item Income Statement"] = {
	filters: [
		{ fieldname: "company", label: __("Company"), fieldtype: "Link", options: "Company", reqd: 1, default: frappe.defaults.get_user_default("Company") },
		{ fieldname: "fiscal_year", label: __("Fiscal Year"), fieldtype: "Link", options: "Fiscal Year", reqd: 1, default: frappe.defaults.get_user_default("fiscal_year") },
		{ fieldname: "budget_month", label: __("Month"), fieldtype: "Select", reqd: 1, default: "January",
			options: ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"] },
		{ fieldname: "view", label: __("View"), fieldtype: "Select", reqd: 1, default: "Item and Customer", options: ["Item and Customer", "Item", "Customer", "Company"] },
	],
};
