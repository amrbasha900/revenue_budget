"""Approved sales of a month as plain rows, shared by costing, the reader and the reports."""

import hashlib
import json

import frappe
from frappe import _
from frappe.utils import flt

from revenue_budget.budget_utils import currency_precision, money
from revenue_budget.permissions import ACTIVE, BUDGET, require_full_scope

LINE_FIELDS = (
	"name", "sales_row_id", "item_code", "item_name", "item_group", "brand", "uom", "planned_qty", "planned_rate",
	"planned_return_quantity", "planned_gross_revenue", "planned_discount_amount", "planned_net_revenue",
	"planned_net_revenue_base", "planned_return_amount", "commercial_discount_amount", "planned_final_net_revenue",
	"planned_final_net_revenue_base", "product_cost_center", "income_account",
)


def approved_sales(company, fiscal_year, budget_month, check_scope=True):
	"""Every approved sales line of the month, with amounts in company currency.

	A cost plan or a release built on part of the month would be wrong without anyone noticing, so
	the read stops unless the user may read every approved budget of the month.
	"""
	filters = {"company": company, "fiscal_year": fiscal_year, "budget_month": budget_month, **ACTIVE}
	if check_scope:
		frappe.has_permission(BUDGET, "read", throw=True)
		require_full_scope(BUDGET, filters, _("approved budget of this month"))
	budgets = frappe.get_all(
		BUDGET, filters=filters, order_by="name asc",
		fields=["name", "customer", "customer_group", "territory", "sales_channel", "currency", "exchange_rate",
			"revision_no", "series", "customer_category"],
	)
	if not budgets:
		return []
	by_name = {budget.name: budget for budget in budgets}
	rows = frappe.get_all(
		"Revenue Budget Item", filters={"parent": ["in", list(by_name)], "parenttype": BUDGET},
		fields=["parent", *LINE_FIELDS], order_by="parent asc, idx asc",
	)
	base_precision = currency_precision(frappe.get_cached_value("Company", company, "default_currency"))
	lines = []
	for row in rows:
		budget = by_name[row.parent]
		rate = flt(budget.exchange_rate) or 1
		line = frappe._dict(row)
		line.update(
			budget=budget.name, revision_no=budget.revision_no, series=budget.series, customer=budget.customer,
			customer_group=budget.customer_group, territory=budget.territory, sales_channel=budget.sales_channel,
			currency=budget.currency, exchange_rate=rate,
			qty=flt(row.planned_qty), return_qty=flt(row.planned_return_quantity),
			net_qty=flt(row.planned_qty) - flt(row.planned_return_quantity),
			gross_base=money(flt(row.planned_gross_revenue) * rate, base_precision),
			net_base=flt(row.planned_net_revenue_base),
			return_base=money(flt(row.planned_return_amount) * rate, base_precision),
			commercial_base=money(flt(row.commercial_discount_amount) * rate, base_precision),
			final_base=flt(row.planned_final_net_revenue_base),
		)
		# The line discount is what separates gross from net, so the three always reconcile.
		line.discount_base = money(line.gross_base - line.net_base, base_precision)
		lines.append(line)
	return lines


def sales_fingerprint(lines):
	"""Changes when a quantity, price, discount, customer or revision of the month's sales changes."""
	payload = sorted(
		[
			line.sales_row_id, line.budget, line.customer, line.sales_channel, line.item_code, repr(flt(line.qty, 6)),
			repr(flt(line.return_qty, 6)), repr(flt(line.gross_base, 6)), repr(flt(line.net_base, 6)),
			repr(flt(line.final_base, 6)), line.product_cost_center or "",
		]
		for line in lines
	)
	return hashlib.sha256(json.dumps(payload).encode()).hexdigest()
