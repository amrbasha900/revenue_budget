"""Planned income statement by item and customer, built only from the `epm.v1` read.

Every posting reaches the company's profit exactly once. The part a sale carries sits in the cell of
its item and customer; the part no sale carries (idle capacity, a retained contract) stays on a row of
its own with its cost center and reason, and is never spread over the customers.
"""

import frappe
from frappe import _
from frappe.utils import flt

from revenue_budget.api.epm_v1 import read_approved_plan
from revenue_budget.budget_utils import period_dates

SALES = {"SALES_GROSS": "GROSS", "LINE_DISCOUNT": "DISCOUNT", "SALES_RETURN": "RETURNS", "COMMERCIAL_DISCOUNT": "COMMERCIAL_DISCOUNT"}
COMPONENT_ORDER = ("RAW", "PACK", "LABOR", "POWER", "DEP")
# Factory cost of the period that entered no product: its expense less what production absorbed.
FACTORY_NET = "FACTORY_NET"
# With one of these the month has no cost that belongs to its approved sales, so it has no profit either.
COST_UNKNOWN = ("NO_COST_PLAN", "COST_PLAN_STALE", "ITEM_WITHOUT_COST")
SUMMED = ("QTY", "GROSS", "DISCOUNT", "RETURNS", "COMMERCIAL_DISCOUNT", "COGS", FACTORY_NET)
VIEWS = {
	"Item and Customer": lambda key: key, "Item": lambda key: (key[0],),
	"Customer": lambda key: (key[1],), "Company": lambda key: ("ALL",),
}


def statement(company, fiscal_year, budget_month):
	"""The month's cells and its unattributed rows, plus the read they came from.

	`cells` is keyed by (item, customer); a cost of an item that belongs to no customer has an empty
	customer. `unattributed` lists the period costs that no sale carries.
	"""
	start, end = period_dates(fiscal_year, budget_month)
	return build(read_approved_plan(company, start, end))


def build(result):
	cells, components, selling, unattributed = {}, set(), set(), []
	precision = result["precision"]
	has_cost = any(month["cost"] for month in result["manifest"]["months"]) and not any(
		issue["code"] in COST_UNKNOWN for issue in result["issues"]
	)

	def cell(row):
		return cells.setdefault((row["item_code"] or "", row["customer"] or ""), dict.fromkeys(SUMMED, 0.0))

	def add(target, metric, amount):
		target[metric] = target.get(metric, 0.0) + amount

	for row in result["rows"]:
		layer, event, amount = row["layer"], row["event"], flt(row["signed_base_amount"])
		if layer == "POSTING" and event in SALES:
			add(cell(row), SALES[event], amount)
		elif layer == "DRIVER" and event == "SALES_QTY":
			add(cell(row), "QTY", flt(row["qty"]))
		elif not has_cost:
			continue
		elif layer == "ATTRIBUTION" and event == "COGS_SALE":
			add(cell(row), "COGS", amount)
		elif layer == "COMPONENT":
			components.add(row["statement_line"])
			add(cell(row), row["statement_line"], amount)
		elif layer == "ATTRIBUTION" and event == "SELLING_SHARE":
			selling.add(row["statement_line"])
			add(cell(row), row["statement_line"], amount)

	if has_cost:
		unattributed = _unattributed(result["rows"], precision)
		selling.update(row["metric"] for row in unattributed if row["metric"] != FACTORY_NET)
	components = [key for key in COMPONENT_ORDER if key in components] + sorted(components - set(COMPONENT_ORDER))
	data = frappe._dict(
		cells=cells, unattributed=unattributed, components=components, selling=sorted(selling), result=result, has_cost=has_cost
	)
	for values in [*cells.values(), *(row["values"] for row in unattributed)]:
		finish(values, data)
	if has_cost:
		_reconcile(data)
	return data


def _unattributed(rows, precision):
	"""What each cost origin still holds after its shares: the origin's postings less what the sales carry."""
	origins, left = {}, {}
	for row in rows:
		if row["event"] in ("FACTORY_EXPENSE", "ABSORPTION", "SELLING_EXPENSE"):
			left[row["root_key"]] = left.get(row["root_key"], 0.0) + flt(row["signed_base_amount"])
			if row["event"] != "ABSORPTION":
				origins[row["root_key"]] = row
		elif row["event"] == "SELLING_SHARE":
			left[row["root_key"]] = left.get(row["root_key"], 0.0) - flt(row["signed_base_amount"])
	reasons = {}
	for row in rows:
		if row["event"] == "RETAINED":
			reasons.setdefault(row["root_key"], []).append(row["reason"])
	found = []
	for root, origin in sorted(origins.items()):
		amount = flt(left[root], precision)
		if not amount:
			continue
		metric = FACTORY_NET if origin["event"] == "FACTORY_EXPENSE" else origin["statement_line"]
		found.append({
			"root_key": root, "metric": metric, "cost_center": origin["original_cost_center"], "account": origin["account"],
			"source_ref": origin["allocation_ref"], "statement_line": origin["statement_line"], "amount": amount,
			"reason": "; ".join(filter(None, reasons.get(root, []))), "values": {**dict.fromkeys(SUMMED, 0.0), metric: amount},
		})
	return found


def _reconcile(data):
	"""The statement and the postings are two readings of the same plan; a cent between them is a defect."""
	precision = data.result["precision"]
	postings = flt(sum(flt(row["signed_base_amount"]) for row in data.result["rows"] if row["layer"] == "POSTING"), precision)
	company = grouped(data, "Company").get(("ALL",))
	if company and company["PRE_ADMIN"] != postings:
		frappe.throw(
			_("The income statement gives {0} and the approved plan gives {1}. The profit is not shown until they agree.").format(
				company["PRE_ADMIN"], postings
			)
		)


def finish(values, data):
	precision = data.result["precision"]
	values["NET"] = flt(values["GROSS"] + values["DISCOUNT"] + values["RETURNS"] + values["COMMERCIAL_DISCOUNT"], precision)
	if data.has_cost:
		values["GROSS_PROFIT"] = flt(values["NET"] + values["COGS"], precision)
		values["PRE_ADMIN"] = flt(values["GROSS_PROFIT"] + values[FACTORY_NET] + sum(flt(values.get(key)) for key in data.selling), precision)
	else:
		# Without a cost plan that fits the approved sales the cost is unknown, which is not the same as zero.
		values.update(dict.fromkeys(("COGS", FACTORY_NET, "GROSS_PROFIT", "PRE_ADMIN")))
	return values


def grouped(data, view):
	"""Add the cells up by item, by customer or for the company. Totals come from cells, not from ratios.

	Only the company view includes the unattributed rows; the other views leave them to `data.unattributed`.
	"""
	index, groups = VIEWS[view], {}
	sources = sorted(data.cells.items())
	if view == "Company":
		sources += [((row["root_key"], ""), row["values"]) for row in data.unattributed]
	for key, values in sources:
		target = groups.setdefault(index(key), dict.fromkeys(SUMMED, 0.0))
		for metric, value in values.items():
			if metric in ("NET", "GROSS_PROFIT", "PRE_ADMIN") or value is None:
				continue
			target[metric] = target.get(metric, 0.0) + value
	for values in groups.values():
		finish(values, data)
	return groups
