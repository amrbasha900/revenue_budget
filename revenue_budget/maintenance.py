"""Fill the fields added to revenue budgets on records that already exist.

Everything here only fills what is empty or derived. Entered values, amounts, names and statuses are
never changed, so the functions are safe to run again.
"""

import frappe
from frappe import _
from frappe.utils import cint, flt

from revenue_budget.budget_utils import (
	currency_precision,
	item_defaults,
	lock_series,
	money,
	new_sales_row_id,
	period_dates,
)

BUDGET = "Customer Revenue Budget"
LINE = "Revenue Budget Item"
# What a line keeps from its item: line field -> item field.
ITEM_SNAPSHOT = {"item_name": "item_name", "item_group": "item_group", "brand": "brand", "uom": "stock_uom"}


def backfill_budgets(dry_run=False):
	"""Give existing budgets their series, period, channel, line identity and derived amounts."""
	report = frappe._dict(budgets=0, lines=0, series=0, skipped=[], conflicts=[])
	names = frappe.get_all(BUDGET, order_by="series_key asc, revision_no asc, creation asc", pluck="name")
	series_seen = set()
	for name in names:
		budget = frappe.get_doc(BUDGET, name)
		try:
			start, end = period_dates(budget.fiscal_year, budget.budget_month)
		except Exception as error:
			report.skipped.append((name, str(error)))
			continue
		report.budgets += 1
		head = {}
		if not budget.period_start:
			head.update(period_start=start, period_end=end)
		if not budget.sales_channel:
			# Budgets entered before the Is Export checkbox are all local.
			head["sales_channel"] = "Export" if cint(budget.is_export) else "Local"
		if not budget.customer_group or not budget.territory:
			customer = frappe.db.get_value("Customer", budget.customer, ["customer_group", "territory"], as_dict=True)
			if customer:
				head.setdefault("customer_group", budget.customer_group or customer.customer_group)
				head.setdefault("territory", budget.territory or customer.territory)
		if not budget.series and not dry_run:
			series = lock_series(budget.company, budget.customer, budget.fiscal_year, budget.budget_month)
			head["series"] = series.name
			if series.name not in series_seen:
				series_seen.add(series.name)
				report.series += 1

		precision = currency_precision(budget.currency)
		base_precision = currency_precision(frappe.get_cached_value("Company", budget.company, "default_currency"))
		inherited = _previous_row_ids(budget)
		totals = dict.fromkeys(("qty", "returns", "commercial", "final", "final_base"), 0.0)
		for row in budget.items:
			line = {}
			if not row.sales_row_id:
				line["sales_row_id"] = inherited.get(row.item_code) or new_sales_row_id()
			if not row.discount_mode:
				line["discount_mode"] = "Percent"
			line.update(_missing_defaults(row, budget.company))
			net = flt(row.planned_net_revenue)
			unit_net = net / flt(row.planned_qty) if flt(row.planned_qty) else 0
			returns = money(flt(row.planned_return_quantity) * unit_net, precision)
			commercial = money(row.commercial_discount_amount, precision)
			final = money(net - returns - commercial, precision)
			final_base = money(final * flt(budget.exchange_rate), base_precision)
			line.update(
				planned_return_amount=returns,
				planned_final_net_revenue=final,
				planned_final_net_revenue_base=final_base,
			)
			totals["qty"] += flt(row.planned_qty)
			totals["returns"] += returns
			totals["commercial"] += commercial
			totals["final"] += final
			totals["final_base"] += final_base
			report.lines += 1
			if not dry_run:
				frappe.db.set_value(LINE, row.name, line, update_modified=False)
		head.update(
			total_qty=totals["qty"],
			total_return_amount=money(totals["returns"], precision),
			total_commercial_discount=money(totals["commercial"], precision),
			total_final_net_revenue=money(totals["final"], precision),
			total_final_net_revenue_base=money(totals["final_base"], base_precision),
		)
		if not dry_run:
			frappe.db.set_value(BUDGET, name, head, update_modified=False)

	report.conflicts = frappe.db.sql(
		f"""select series_key, count(*) from `tab{BUDGET}`
		where budget_status='Active' and docstatus=1 group by series_key having count(*) > 1"""
	)
	return report


def _previous_row_ids(budget):
	"""A revision keeps the line identity of the budget it replaced, matched by item."""
	if not budget.supersedes:
		return {}
	rows = frappe.get_all(
		LINE, filters={"parent": budget.supersedes, "parenttype": BUDGET}, fields=["item_code", "sales_row_id"]
	)
	return {row.item_code: row.sales_row_id for row in rows if row.sales_row_id}


def _missing_defaults(row, company):
	if row.product_cost_center and row.income_account:
		return {}
	defaults = item_defaults(row.item_code, company, row.item_group, row.brand)
	values = {}
	if not row.product_cost_center and defaults.cost_center:
		values["product_cost_center"] = defaults.cost_center
	if not row.income_account and defaults.income_account:
		values["income_account"] = defaults.income_account
	return values


def _missing_item_data(row):
	missing = [field for field in ITEM_SNAPSHOT if not row.get(field)]
	if not missing:
		return {}
	item = frappe.db.get_value("Item", row.item_code, list(ITEM_SNAPSHOT.values()), as_dict=True) or {}
	return {field: item[ITEM_SNAPSHOT[field]] for field in missing if item.get(ITEM_SNAPSHOT[field])}


@frappe.whitelist()
def fill_missing_line_defaults(company=None, fiscal_year=None, budget_month=None, drafts_only=1):
	"""Fill what budget lines miss from the item: name, group, brand, unit, cost center and income account.

	The cost center and the account come from the item, its group, then its brand. Lines that already
	hold a value keep it, and a value nobody has set yet stays empty. Approved budgets are left alone
	unless drafts_only is off. A cost center filled on one changes the sales its month's approved cost
	plan was made with, so those plans are returned in `revise_cost_plans`.
	"""
	frappe.only_for(("System Manager", "Accounts Manager", "Sales Manager"))
	filters = {"budget_status": "Draft" if cint(drafts_only) else ["in", ("Draft", "Active")]}
	for key, value in (("company", company), ("fiscal_year", fiscal_year), ("budget_month", budget_month)):
		if value:
			filters[key] = value
	result = frappe._dict(lines_checked=0, lines_filled=0, still_empty=0, revise_cost_plans=[])
	months = set()
	budgets = frappe.get_list(
		BUDGET, filters=filters, fields=["name", "company", "fiscal_year", "budget_month", "budget_status"], limit_page_length=0
	)
	for budget in budgets:
		rows = frappe.get_all(
			LINE,
			filters={"parent": budget.name, "parenttype": BUDGET},
			fields=["name", "item_code", *ITEM_SNAPSHOT, "product_cost_center", "income_account"],
		)
		for row in rows:
			if all(row.get(field) for field in (*ITEM_SNAPSHOT, "product_cost_center", "income_account")):
				continue
			result.lines_checked += 1
			values = _missing_item_data(row)
			row.update(values)
			defaults = _missing_defaults(row, budget.company)
			row.update(defaults)
			values.update(defaults)
			if values:
				frappe.db.set_value(LINE, row.name, values, update_modified=False)
				result.lines_filled += 1
			if "product_cost_center" in values and budget.budget_status == "Active":
				months.add((budget.company, budget.fiscal_year, budget.budget_month))
			if not row.product_cost_center or not row.income_account:
				result.still_empty += 1
	for month in sorted(months):
		same_month = dict(zip(("company", "fiscal_year", "budget_month"), month, strict=True))
		result.revise_cost_plans += frappe.get_all(
			"Item Cost Plan", filters={**same_month, "docstatus": 1, "plan_status": "Active"}, pluck="name"
		)
	return result
