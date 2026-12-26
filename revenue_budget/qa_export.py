"""Export the planned figures of a month in the layout of the joint QA pack (`observed.csv`).

Only what this app owns is exported. The admin share, operating profit and the after-allocation
view belong to Financial Budget and are left out rather than written as zero.
"""

import frappe
from frappe.utils import flt

from revenue_budget.item_income import FACTORY_NET, grouped, statement

HEADER = ("month", "basis", "view", "member", "metric", "value")
VIEWS = (("ITEM_CUSTOMER", "Item and Customer"), ("ITEM", "Item"), ("CUSTOMER", "Customer"), ("COMPANY", "Company"))


def observed(company, fiscal_year, budget_month, names=None):
	"""Rows of (month, PLAN, view, member, metric, value). `names` maps local ids to the pack's ids."""
	names = names or {}
	data = statement(company, fiscal_year, budget_month)
	month = data.result["period_start"][:7]
	rows = []

	def put(view, member, metric, value):
		if value is not None:
			rows.append((month, "PLAN", view, member, metric, f"{flt(value, 2) + 0:.2f}"))

	def alias(value):
		return names.get(value, value)

	optional = [metric for metric in ("RETURNS", "COMMERCIAL_DISCOUNT") if any(values[metric] for values in data.cells.values())]
	factory = [FACTORY_NET] if any(row["metric"] == FACTORY_NET for row in data.unattributed) else []
	metrics = ["QTY", "GROSS", "DISCOUNT", *optional, "NET", *data.components, "COGS", "GROSS_PROFIT", *factory, *data.selling, "PRE_ADMIN"]
	for code, view in VIEWS:
		for key, values in grouped(data, view).items():
			member = "~".join(alias(part) or "UNASSIGNED" for part in key)
			for metric in metrics:
				put(code, member, metric, values.get(metric, 0.0))

	if not data.has_cost:
		# The sales are approved and the cost does not fit them: no profit, center or stock figure is final.
		return rows

	for row in data.unattributed:
		center = frappe.db.get_value("Cost Center", row["cost_center"], "cost_center_number") or row["cost_center"]
		put("UNATTRIBUTED", f"{alias(center)}~{row['root_key'].split('|')[3]}", "PRE_ADMIN", row["amount"])

	centers, lines = {}, {}
	for row in data.result["rows"]:
		if row["layer"] != "POSTING":
			continue
		center = row["original_cost_center"]
		number = alias(frappe.db.get_value("Cost Center", center, "cost_center_number") or center) if center else "UNASSIGNED"
		centers[number] = centers.get(number, 0.0) + flt(row["signed_base_amount"])
		if row["event"] in ("FACTORY_EXPENSE", "ABSORPTION"):
			lines[(number, row["statement_line"])] = lines.get((number, row["statement_line"]), 0.0) + flt(row["signed_base_amount"])
	for number, value in sorted(centers.items()):
		put("ORIGINAL_CC", number, "OPERATING_PROFIT", value)
	for (number, line), value in sorted(lines.items()):
		put("ORIGINAL_CC", number, line, value)

	for row in data.result["rows"]:
		if row["layer"] == "DRIVER" and row["event"] in ("PRODUCTION", "CLOSING_STOCK"):
			item = alias(row["item_code"])
			if row["event"] == "PRODUCTION":
				put("STOCK", item, "PRODUCTION", row["source_amount"])
			else:
				put("STOCK", item, "CLOSING", row["source_amount"])
				put("STOCK", item, "CLOSING_QTY", row["qty"])
	return rows


def write_csv(path, company, fiscal_year, budget_month, names=None):
	import csv

	with open(path, "w", newline="", encoding="utf-8") as handle:
		writer = csv.writer(handle)
		writer.writerow(HEADER)
		writer.writerows(observed(company, fiscal_year, budget_month, names))
	return path
