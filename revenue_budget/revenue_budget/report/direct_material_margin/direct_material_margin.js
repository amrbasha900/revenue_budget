(() => {
	const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
	const METHOD = "revenue_budget.revenue_budget.report.direct_material_margin.direct_material_margin.get_rankings";

	const select = (fieldname, label, options, value, more = {}) => ({
		fieldname, label: __(label), fieldtype: "Select", default: value,
		options: options.map((option) => ({ value: option, label: option && __(option) })), ...more,
	});
	const many = (fieldname, label, doctype) => ({
		fieldname, label: __(label), fieldtype: "MultiSelectList", options: doctype,
		get_data: (text) => frappe.db.get_link_options(doctype, text),
	});

	const escape = (value) => frappe.utils.escape_html(String(value ?? ""));
	// Card amounts are whole and without a symbol so ten rows stay readable; the title names the currency.
	const plain = (value, fieldtype) =>
		value == null ? "—" : fieldtype === "Percent" ? `${format_number(value, null, 1)}%` : format_number(value, null, 0);

	// Each card: title, rows, the figure it ranks by, and the figure beside it that gives its scale.
	const CARDS = [
		["top_margin", "Top Items by Product Margin", ["margin", "Currency"], ["margin_percent", "Percent"]],
		["top_percent", "Top Items by Product Margin %", ["margin_percent", "Percent"], ["sales", "Currency"]],
		["low_percent", "Lowest Items by Product Margin %", ["margin_percent", "Percent"], ["sales", "Currency"]],
		["customers", "Top Customers by Product Margin", ["margin", "Currency"], ["margin_percent", "Percent"]],
		["materials", "Materials With the Highest Cost", ["cost", "Currency"], ["share", "Percent"]],
		["losses", "Items Sold Below Their Material Cost", ["margin", "Currency"], ["sales", "Currency"]],
		["uncosted", "Items Without a Material Cost", ["sales", "Currency"], null],
	];
	const HEADINGS = { margin: "Product Margin", margin_percent: "Product Margin %", sales: "Sales", cost: "Direct Material Cost", share: "Share of Material Cost %" };

	function panel_of(report) {
		if (!report._dmm_panel) {
			report._dmm_panel = $(`<section class="dmm-panel">
				<style>
					.dmm-panel{display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:14px;padding:14px 15px}
					.dmm-card{border:1px solid var(--border-color);border-radius:10px;padding:14px;background:var(--card-bg,var(--fg-color));min-width:0}
					.dmm-card h5{font-size:13px;font-weight:600;margin:0 0 8px}
					.dmm-scroll{max-height:196px;overflow-y:auto}
					.dmm-card table{width:100%;font-size:12px;table-layout:fixed}
					.dmm-card th{position:sticky;top:0;background:var(--card-bg,var(--fg-color));color:var(--text-muted);font-weight:500;padding:3px 4px}
					.dmm-card td{padding:4px;border-top:1px solid var(--border-color);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
					.dmm-card .dmm-name{width:46%;text-align:start}
					.dmm-card .dmm-number{text-align:end;font-variant-numeric:tabular-nums}
				</style><div class="dmm-cards" style="display:contents"></div></section>`);
		}
		report._dmm_panel.insertBefore(report.$report);
		return report._dmm_panel.find(".dmm-cards");
	}

	function card([key, title, main, side], data) {
		const rows = data[key] || [];
		if (!rows.length) return "";
		const columns = [main, side].filter(Boolean);
		const head = columns.map(([name]) => `<th class="dmm-number">${escape(__(HEADINGS[name]))}</th>`).join("");
		const body = rows.map((row) => `<tr>
			<td class="dmm-name" title="${escape(row.code)} · ${escape(row.name)}">${escape(row.name)}</td>
			${columns.map(([name, type]) => `<td class="dmm-number"><span dir="ltr">${plain(row[name], type)}</span></td>`).join("")}</tr>`).join("");
		return `<div class="dmm-card"><h5>${escape(__(title))} <span class="text-muted">(${escape(data.currency)})</span></h5><div class="dmm-scroll"><table>
			<thead><tr><th class="dmm-name">${escape(__("Name"))}</th>${head}</tr></thead><tbody>${body}</tbody></table></div></div>`;
	}

	function load_cards(report) {
		const host = panel_of(report);
		// A slower answer for older filters must not replace the cards of the current ones.
		const generation = (report._dmm_generation = (report._dmm_generation || 0) + 1);
		host.html(`<div class="text-muted">${escape(__("Loading cards…"))}</div>`);
		frappe.call({
			method: METHOD,
			args: { filters: report.get_filter_values() },
			callback({ message }) {
				if (generation !== report._dmm_generation) return;
				host.html(CARDS.map((entry) => card(entry, message || {})).join(""));
			},
			error() {
				if (generation === report._dmm_generation) host.text(__("The cards could not be loaded."));
			},
		});
	}

	frappe.query_reports["Direct Material Margin"] = {
		filters: [
			{ fieldname: "company", label: __("Company"), fieldtype: "Link", options: "Company", reqd: 1, default: frappe.defaults.get_user_default("Company") },
			{ fieldname: "fiscal_year", label: __("Fiscal Year"), fieldtype: "Link", options: "Fiscal Year", reqd: 1, default: frappe.defaults.get_user_default("fiscal_year") },
			select("from_month", "From Month", ["", ...MONTHS], ""),
			select("to_month", "To Month", ["", ...MONTHS], ""),
			select("view", "View", ["Item", "Customer", "Customer > Item", "Item > Customer", "Item Group > Item", "Customer Category > Customer", "Customer Category > Item"], "Item"),
			select("sales_basis", "Sales Basis", ["Net Sales", "After Line Discount", "Before Discounts"], "Net Sales"),
			select("rate_source", "Material Cost Source", ["Price List", "BOM", "Stock Valuation"], "Price List"),
			select("sort_by", "Sort By", ["Product Margin", "Product Margin %", "Sales", "Direct Material Cost", "Total Content", "Name"], "Product Margin"),
			{
				fieldname: "monthly", label: __("Monthly Columns"), fieldtype: "MultiSelectList",
				get_data: (text) => ["Direct Material Cost", "Sales", "Product Margin", "Product Margin %", "Quantity", "Total Content"]
					.map((value) => ({ value, description: __(value) }))
					.filter((row) => `${row.value} ${row.description}`.toLowerCase().includes((text || "").toLowerCase())),
			},
			many("finished_item", "Finished Item", "Item"),
			many("finished_item_group", "Finished Item Group", "Item Group"),
			many("customer", "Customer", "Customer"),
			many("customer_category", "Customer Category", "Revenue Budget Customer Category"),
			select("channel", "Sales Channel", ["All", "Local", "Export"], "All"),
			many("raw_material", "Uses Raw Material", "Item"),
			{ fieldname: "show_bom", label: __("Show BOM Tree"), fieldtype: "Check", default: 0 },
		],
		tree: true,
		name_field: "row_id",
		parent_field: "parent_id",
		initial_depth: 1,
		formatter(value, row, column, data, default_formatter) {
			// An unknown figure stays blank; the default formatter would show it as zero.
			if (value == null || value === "") return "";
			const text = default_formatter(value, row, column, data);
			if (!data) return text;
			if (["margin", "margin_percent"].includes(column.fieldname) && value < 0) return `<span class="text-danger">${text}</span>`;
			if (data.row_type === "total" || (data.indent === 0 && column.fieldname === "label")) return `<strong>${text}</strong>`;
			return ["material", "assembly"].includes(data.row_type) ? `<span class="text-muted">${text}</span>` : text;
		},
		onload(report) {
			// Frappe 15 ignores the default of a MultiSelectList filter.
			const monthly = report.get_filter("monthly");
			if (!monthly.get_value()?.length) monthly.set_value(["Direct Material Cost"]);
		},
		after_datatable_render() {
			if (frappe.query_report) load_cards(frappe.query_report);
		},
	};
})();
