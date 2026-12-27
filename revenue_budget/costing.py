"""Planned item costing without hours: materials per unit, imported conversion shares, moving average.

Planning assumption for the month: the opening stock and the month's good production are both
available before the month's sales, so every unit sold carries the same average cost. Nothing here
reads or writes the stock or general ledger.
"""

import json

import frappe
from frappe import _
from frappe.utils import flt

from revenue_budget.budget_utils import allocate, money

MATERIALS = ("RAW", "PACK")
OPENING = "OPENING"
EPS = 1e-9


def cost_item(row, conversion, sold_qty, opening_components, precision):
	"""Fill the result fields of one Item Cost Plan Item row. Returns its component table."""
	exceptions = []
	opening_qty, production_qty = flt(row.opening_qty), flt(row.production_qty)
	if opening_qty < 0 or production_qty < 0 or flt(row.opening_value) < 0:
		frappe.throw(_("Item {0}: quantities and values cannot be negative.").format(row.item_code))

	produced = {
		"RAW": money(production_qty * flt(row.raw_unit_cost), precision),
		"PACK": money(production_qty * flt(row.pack_unit_cost), precision),
	}
	for cost_type, amount in sorted(conversion.items()):
		produced[cost_type] = money(produced.get(cost_type, 0) + amount, precision)
	if not production_qty and any(conversion.values()):
		exceptions.append(_("Conversion cost {0} with no good production: review the share.").format(money(sum(conversion.values()), precision)))

	opening = {key: flt(value) for key, value in (opening_components or {}).items() if flt(value)}
	if abs(sum(opening.values()) - flt(row.opening_value)) > 10 ** -precision / 2:
		# The opening value was entered or changed by hand: its make-up is not known.
		opening = {OPENING: flt(row.opening_value)} if flt(row.opening_value) else {}
	if opening_qty and not flt(row.opening_value):
		exceptions.append(_("Opening quantity {0} has no value.").format(opening_qty))

	keys = [*MATERIALS, *sorted(set(produced) - set(MATERIALS)), *sorted(set(opening) - set(produced))]
	pool = {key: money(flt(opening.get(key)) + flt(produced.get(key)), precision) for key in keys}
	total_qty = opening_qty + production_qty
	total_value = money(sum(pool.values()), precision)
	production_value = money(sum(produced.values()), precision)

	if sold_qty > total_qty + EPS:
		exceptions.append(
			_("Sales {0} exceed opening plus production {1}: {2} units have no cost.").format(sold_qty, total_qty, sold_qty - total_qty)
		)
		costed_qty = total_qty
	else:
		costed_qty = sold_qty
	if costed_qty and not total_value:
		exceptions.append(_("Sold item has no material or conversion cost."))
	if total_qty <= EPS:
		cogs = 0.0
	elif abs(costed_qty - total_qty) <= EPS:
		cogs = total_value
	else:
		cogs = money(total_value * costed_qty / total_qty, precision)
	# The components of what was sold always add up to its cost, to the cent.
	sold = allocate(cogs, [(key, pool[key]) for key in keys], precision)
	components = {
		key: {
			"opening": money(opening.get(key, 0), precision), "production": money(produced.get(key, 0), precision),
			"cogs": sold.get(key, 0.0), "closing": money(pool[key] - sold.get(key, 0.0), precision),
		}
		for key in keys
		if pool[key] or opening.get(key) or produced.get(key)
	}
	surplus = opening_qty - sold_qty - flt(row.target_closing_qty)
	row.update(
		{
			"production_value": production_value, "sold_qty": sold_qty,
			"unit_cost": total_value / total_qty if total_qty > EPS else 0,
			"cogs": cogs, "closing_qty": max(total_qty - costed_qty, 0), "closing_value": money(total_value - cogs, precision),
			"surplus_opening_qty": surplus if surplus > EPS else 0,
			"components": json.dumps(components, sort_keys=True), "exception": "\n".join(exceptions),
		}
	)
	return components


def required_production(sold_qty, opening_qty, target_closing_qty):
	"""Good output needed for the month. Opening stock above the need is shown as surplus, never as negative production."""
	return max(0.0, flt(sold_qty) + flt(target_closing_qty) - flt(opening_qty))


def split_to_sales(components, lines, precision):
	"""Share an item's cost of goods sold among its sales lines by net quantity.

	Returns {sales_row_id: {component: amount}}. Each component is split on its own with the largest
	remainder, so the lines add up to the item for every component.
	"""
	weights = [(line.sales_row_id, max(flt(line.net_qty), 0)) for line in lines]
	result = {line.sales_row_id: {} for line in lines}
	for key, values in sorted(components.items()):
		if not flt(values.get("cogs")):
			continue
		for row_id, amount in allocate(values["cogs"], weights, precision).items():
			if amount:
				result[row_id][key] = amount
	return result


def bom_unit_costs(item_code, packing_groups, prices=None):
	"""Material and packing cost per unit from the item's default BOM.

	Without `prices` the BOM's own saved amounts are used. With `prices` (item to price of one stock unit)
	the exploded BOM quantities are priced from them, and materials with no price are listed in `unpriced`.
	"""
	materials = bom_materials(item_code)
	if not materials:
		return None
	raw = pack = 0.0
	unpriced = []
	for row in materials.rows:
		if prices is None:
			amount = flt(row.amount)
		elif row.item_code in prices:
			amount = flt(row.stock_qty) * prices[row.item_code]
		else:
			unpriced.append(row.item_code)
			continue
		if row.item_group in packing_groups:
			pack += amount
		else:
			raw += amount
	return frappe._dict(
		bom=materials.bom, materials={row.item_code: row.item_group for row in materials.rows}, unpriced=sorted(set(unpriced)),
		raw_unit_cost=raw / materials.quantity, pack_unit_cost=pack / materials.quantity,
	)


def bom_materials(item_code):
	"""The exploded materials of the item's active default BOM, or None when there is none."""
	bom = frappe.db.get_value(
		"BOM", {"item": item_code, "is_default": 1, "is_active": 1, "docstatus": 1}, ["name", "quantity"], as_dict=True
	)
	if not bom or not flt(bom.quantity):
		return None
	rows = frappe.get_all(
		"BOM Explosion Item", filters={"parent": bom.name}, fields=["item_code", "stock_qty", "amount"]
	)
	groups = dict(frappe.get_all("Item", filters={"name": ["in", [row.item_code for row in rows] or [""]]}, fields=["name", "item_group"], as_list=True))
	for row in rows:
		row.item_group = groups.get(row.item_code)
	return frappe._dict(bom=bom.name, quantity=flt(bom.quantity), rows=rows)
