/* Revenue Budget tools: one place for the bulk jobs of a planning month. No external libraries. */
frappe.pages["revenue-budget-tools"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({ parent: wrapper, title: __("Revenue Budget Tools"), single_column: true });

	const tools = [
		{
			icon: "edit",
			title: __("Bulk Percentage Update"),
			text: __("Raise or lower quantities and prices of a month by a percentage, for all customers, chosen customers or chosen items. Preview first; approved budgets get a new revision."),
			action: __("New Bulk Update"),
			run: () => frappe.new_doc("Revenue Budget Bulk Update"),
			list: "Revenue Budget Bulk Update",
		},
		{
			icon: "upload",
			title: __("Import Sales Plan"),
			text: __("Load a month's plan from Excel or CSV as draft budgets. Every problem is listed by row and column, and nothing is saved until the file is clean."),
			action: __("New Import"),
			run: () => frappe.new_doc("Revenue Budget Import", { source_type: "Excel File" }),
			list: "Revenue Budget Import",
		},
		{
			icon: "duplicate",
			title: __("Copy a Previous Month"),
			text: __("Start a new month from an approved month, with an optional percentage on quantities and prices. The copies are drafts with a fresh approval."),
			action: __("Copy Month"),
			run: () => frappe.new_doc("Revenue Budget Import", { source_type: "Previous Month" }),
		},
		{
			icon: "tool",
			title: __("Fill Missing Accounts and Cost Centers"),
			text: __("After defaults are set on items or item groups, fill the empty income account and cost center on a month's budget lines. Existing values are kept."),
			action: __("Fill Now"),
			run: fill_defaults,
		},
	];

	page.main.html(`
		<style>
			.rbt{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:14px;padding:16px 4px}
			.rbt-card{background:var(--card-bg,var(--fg-color));border:1px solid var(--border-color);border-radius:12px;padding:18px;display:flex;flex-direction:column;gap:10px}
			.rbt-card h4{margin:0;font-size:15px;font-weight:700}
			.rbt-card p{margin:0;color:var(--text-muted);font-size:13px;line-height:1.6;flex:1}
			.rbt-actions{display:flex;gap:8px;flex-wrap:wrap}
		</style>
		<div class="rbt"></div>`);
	const grid = page.main.find(".rbt");
	tools.forEach((tool) => {
		const card = $(`<div class="rbt-card"><h4></h4><p></p><div class="rbt-actions"></div></div>`).appendTo(grid);
		card.find("h4").text(tool.title);
		card.find("p").text(tool.text);
		$(`<button class="btn btn-primary btn-sm"></button>`).text(tool.action).on("click", tool.run).appendTo(card.find(".rbt-actions"));
		if (tool.list) {
			$(`<button class="btn btn-default btn-sm"></button>`)
				.text(__("History"))
				.on("click", () => frappe.set_route("List", tool.list))
				.appendTo(card.find(".rbt-actions"));
		}
	});

	function fill_defaults() {
		const dialog = new frappe.ui.Dialog({
			title: __("Fill Missing Accounts and Cost Centers"),
			fields: [
				{ fieldname: "company", label: __("Company"), fieldtype: "Link", options: "Company", reqd: 1, default: frappe.defaults.get_user_default("Company") },
				{ fieldname: "fiscal_year", label: __("Fiscal Year"), fieldtype: "Link", options: "Fiscal Year", reqd: 1 },
				{ fieldname: "budget_month", label: __("Budget Month"), fieldtype: "Select", options: ["", "January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"], description: __("Leave empty for the whole year.") },
			],
			primary_action_label: __("Fill Now"),
			primary_action(values) {
				frappe.call({ method: "revenue_budget.maintenance.fill_missing_line_defaults", args: values, freeze: true }).then((r) => {
					dialog.hide();
					const out = r.message || {};
					frappe.msgprint(__("{0} lines were filled. {1} lines still have no default on their item or item group.", [out.lines_filled || 0, out.still_empty || 0]));
				});
			},
		});
		dialog.show();
	}
};
