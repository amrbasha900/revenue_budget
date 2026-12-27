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
			icon: "file",
			title: __("Monthly Cost Plan"),
			text: __("One cost sheet per month: import the totals and their item shares from a two-sheet file, review the item costing, then send it for approval."),
			action: __("New Cost Plan"),
			run: () => frappe.new_doc("Item Cost Plan"),
			list: "Item Cost Plan",
		},
		{
			icon: "review",
			title: __("Month Readiness Review"),
			text: __("See what is still missing before finance can read the month: unapproved budgets, lines without a cost center, a missing or outdated cost plan."),
			action: __("Review Month"),
			run: review_month,
		},
		{
			icon: "table",
			title: __("Item Income Statement"),
			text: __("Planned sales, cost of goods sold by component, selling cost and profit before admin, by item and customer."),
			action: __("Open Report"),
			run: () => frappe.set_route("query-report", "Item Income Statement"),
		},
		{
			icon: "chart",
			title: __("Direct Material Margin"),
			text: __("Planned sales against raw and packing material cost, by item and customer, with the BOM behind each cost and the best and worst items."),
			action: __("Open Report"),
			run: () => frappe.set_route("query-report", "Direct Material Margin"),
		},
		{
			icon: "tool",
			title: __("Fill Missing Accounts and Cost Centers"),
			text: __("After defaults are set on items, item groups or brands, fill the empty item data, income account and cost center on a month's budget lines. Existing values are kept."),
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

	const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];

	function review_month() {
		const dialog = new frappe.ui.Dialog({
			title: __("Month Readiness Review"),
			fields: [
				{ fieldname: "company", label: __("Company"), fieldtype: "Link", options: "Company", reqd: 1, default: frappe.defaults.get_user_default("Company") },
				{ fieldname: "fiscal_year", label: __("Fiscal Year"), fieldtype: "Link", options: "Fiscal Year", reqd: 1 },
				{ fieldname: "budget_month", label: __("Budget Month"), fieldtype: "Select", options: MONTHS, reqd: 1 },
				{ fieldname: "result", fieldtype: "HTML" },
			],
			primary_action_label: __("Review Month"),
			primary_action(values) {
				frappe.call({ method: "revenue_budget.readiness.review", args: { company: values.company, fiscal_year: values.fiscal_year, budget_month: values.budget_month }, freeze: true }).then((r) => {
					const out = r.message;
					const box = dialog.fields_dict.result.$wrapper.empty();
					$("<p></p>").css("font-weight", 700).text(out.ready ? __("The month is ready for finance.") : __("The month is not ready yet.")).appendTo(box);
					const list = $("<ul></ul>").appendTo(box);
					(out.issues || []).forEach((issue) => $("<li></li>").text(`${issue.severity}: ${issue.message}`).appendTo(list));
					const totals = out.totals || {};
					const lines = [[__("Net Quantity"), totals.QTY], [__("Gross Sales"), totals.GROSS], [__("Net Sales"), totals.NET], [__("Cost of Goods Sold"), totals.COGS], [__("Gross Profit"), totals.GROSS_PROFIT], [__("Profit Before Admin"), totals.PRE_ADMIN]];
					const table = $('<table class="table table-bordered"></table>').appendTo(box);
					lines.forEach(([label, value]) => {
						const row = $("<tr></tr>").appendTo(table);
						$("<td></td>").text(label).appendTo(row);
						$('<td class="text-right"></td>').text(value === null || value === undefined ? __("Not available") : format_number(value, null, 2)).appendTo(row);
					});
				});
			},
		});
		dialog.show();
	}

	function fill_defaults() {
		const dialog = new frappe.ui.Dialog({
			title: __("Fill Missing Accounts and Cost Centers"),
			fields: [
				{ fieldname: "company", label: __("Company"), fieldtype: "Link", options: "Company", reqd: 1, default: frappe.defaults.get_user_default("Company") },
				{ fieldname: "fiscal_year", label: __("Fiscal Year"), fieldtype: "Link", options: "Fiscal Year", reqd: 1 },
				{ fieldname: "budget_month", label: __("Budget Month"), fieldtype: "Select", options: ["", "January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"], description: __("Leave empty for the whole year.") },
				{ fieldname: "drafts_only", label: __("Drafts Only"), fieldtype: "Check", default: 1, description: __("Clear it to fill approved budgets too. The approved cost plan of a month may then need a new revision.") },
			],
			primary_action_label: __("Fill Now"),
			primary_action(values) {
				frappe.call({ method: "revenue_budget.maintenance.fill_missing_line_defaults", args: values, freeze: true }).then((r) => {
					dialog.hide();
					const out = r.message || {};
					const lines = [__("{0} lines were filled. {1} lines still have no default on their item, item group or brand.", [out.lines_filled || 0, out.still_empty || 0])];
					const plans = out.revise_cost_plans || [];
					if (plans.length) lines.push(__("A cost center was filled on approved budgets, so these cost plans need a new revision: {0}", [plans.map((name) => frappe.utils.get_form_link("Item Cost Plan", name, true)).join(", ")]));
					frappe.msgprint(lines.join("<br><br>"));
				});
			},
		});
		dialog.show();
	}
};
