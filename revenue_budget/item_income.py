"""Planned income statement by item and customer, built only from the `epm.v1` read."""

import frappe
from frappe import _
from frappe.utils import flt

from revenue_budget.api.epm_v1 import read_approved_plan
from revenue_budget.budget_utils import period_dates

SALES = {"SALES_GROSS": "GROSS", "LINE_DISCOUNT": "DISCOUNT", "SALES_RETURN": "RETURNS", "COMMERCIAL_DISCOUNT": "COMMERCIAL_DISCOUNT"}
COMPONENT_ORDER = ("RAW", "PACK", "LABOR", "POWER", "DEP")
UNALLOCATED = "Unallocated"


def statement(company, fiscal_year, budget_month):
	"""Cells keyed by (item, customer) with each statement line, plus the read they came from."""
	start, end = period_dates(fiscal_year, budget_month)
	result = read_approved_plan(company, start, end)
	cells, components, selling = {}, set(), set()

	def cell(row):
		key = (row["item_code"] or UNALLOCATED, row["customer"] or UNALLOCATED)
		return cells.setdefault(key, {"QTY": 0.0, "GROSS": 0.0, "DISCOUNT": 0.0, "RETURNS": 0.0, "COMMERCIAL_DISCOUNT": 0.0, "COGS": 0.0})

	for row in result["rows"]:
		layer, event, amount = row["layer"], row["event"], flt(row["signed_base_amount"])
		if layer == "POSTING" and event in SALES:
			cell(row)[SALES[event]] += amount
		elif layer == "DRIVER" and event == "SALES_QTY":
			cell(row)["QTY"] += flt(row["qty"])
		elif layer == "ATTRIBUTION" and event == "COGS_SALE":
			cell(row)["COGS"] += amount
		elif layer == "COMPONENT":
			components.add(row["statement_line"])
			target = cell(row)
			target[row["statement_line"]] = target.get(row["statement_line"], 0.0) + amount
		elif layer == "ATTRIBUTION" and event == "SELLING_SHARE":
			selling.add(row["statement_line"])
			target = cell(row)
			target[row["statement_line"]] = target.get(row["statement_line"], 0.0) + amount
	components = [key for key in COMPONENT_ORDER if key in components] + sorted(components - set(COMPONENT_ORDER))
	selling = sorted(selling)
	precision = result["precision"]
	has_cost = any(month["cost"] for month in result["manifest"]["months"])
	for values in cells.values():
		finish(values, components, selling, precision, has_cost)
	return frappe._dict(cells=cells, components=components, selling=selling, result=result, has_cost=has_cost)


def finish(values, components, selling, precision, has_cost):
	values["NET"] = flt(values["GROSS"] + values["DISCOUNT"] + values["RETURNS"] + values["COMMERCIAL_DISCOUNT"], precision)
	# Without an approved cost plan the cost lines are unknown, which is not the same as zero.
	values["GROSS_PROFIT"] = flt(values["NET"] + values["COGS"], precision) if has_cost else None
	values["PRE_ADMIN"] = flt(values["GROSS_PROFIT"] + sum(flt(values.get(key)) for key in selling), precision) if has_cost else None
	if not has_cost:
		values["COGS"] = None
	return values


def grouped(data, view):
	"""Add the cells up by item, by customer or for the company. Totals come from cells, not from ratios."""
	index = {"Item and Customer": lambda key: key, "Item": lambda key: (key[0],), "Customer": lambda key: (key[1],), "Company": lambda key: ("ALL",)}[view]
	groups = {}
	for key, values in sorted(data.cells.items()):
		target = groups.setdefault(index(key), {})
		for metric, value in values.items():
			if metric in ("NET", "GROSS_PROFIT", "PRE_ADMIN") or value is None:
				continue
			target[metric] = target.get(metric, 0.0) + value
	for values in groups.values():
		for metric in ("QTY", "GROSS", "DISCOUNT", "RETURNS", "COMMERCIAL_DISCOUNT", "COGS"):
			values.setdefault(metric, 0.0)
		finish(values, data.components, data.selling, data.result["precision"], data.has_cost)
	return groups
