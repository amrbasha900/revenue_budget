"""Planned material prices from one buying price list."""

import frappe
from frappe import _
from frappe.utils import flt, getdate

from revenue_budget.budget_utils import company_settings


def default_price_list(company):
	return company_settings(company).material_price_list


def price_list_rates(price_list, item_codes, on_date, currency):
	"""Price of one stock unit of each item, in `currency`, as the price list stands on `on_date`.

	An item with no usable price is left out, so the caller decides what a gap means. A price with no
	supplier wins over a supplier's price, and a price in the stock UOM wins over one that needs converting.
	"""
	codes = sorted(set(item_codes))
	if not codes:
		return {}
	source = frappe.db.get_value("Price List", price_list, ["currency", "enabled", "buying"], as_dict=True)
	if not source or not source.enabled or not source.buying:
		frappe.throw(_("{0} is not an enabled buying price list.").format(frappe.bold(price_list)))
	on_date = getdate(on_date)
	exchange = _exchange_rate(source.currency, currency, on_date)

	stock_uom = dict(frappe.get_all("Item", filters={"name": ["in", codes]}, fields=["name", "stock_uom"], as_list=True))
	factors = {
		(row.parent, row.uom): flt(row.conversion_factor)
		for row in frappe.get_all(
			"UOM Conversion Detail", filters={"parent": ["in", codes], "parenttype": "Item"},
			fields=["parent", "uom", "conversion_factor"],
		)
	}
	prices = frappe.get_all(
		"Item Price",
		filters={"price_list": price_list, "item_code": ["in", codes]},
		fields=["item_code", "price_list_rate", "uom", "valid_from", "valid_upto", "supplier", "batch_no"],
		order_by="valid_from desc, modified desc",
	)
	best = {}
	for price in prices:
		if price.batch_no or flt(price.price_list_rate) <= 0:
			continue
		if (price.valid_from and getdate(price.valid_from) > on_date) or (price.valid_upto and getdate(price.valid_upto) < on_date):
			continue
		in_stock_uom = not price.uom or price.uom == stock_uom.get(price.item_code)
		factor = 1 if in_stock_uom else factors.get((price.item_code, price.uom))
		if not factor:
			continue
		# Lower is better; rows arrive newest first, so the first row of a rank is kept.
		rank = (bool(price.supplier), not in_stock_uom)
		if price.item_code not in best or rank < best[price.item_code][0]:
			best[price.item_code] = (rank, flt(price.price_list_rate) / factor * exchange)
	return {item_code: rate for item_code, (_rank, rate) in best.items()}


def _exchange_rate(source, target, on_date):
	if not source or source == target:
		return 1.0
	rate = frappe.db.get_value(
		"Currency Exchange",
		{"from_currency": source, "to_currency": target, "date": ["<=", on_date], "for_buying": 1},
		"exchange_rate", order_by="date desc, modified desc",
	)
	if flt(rate) <= 0:
		frappe.throw(
			_("The material price list is in {0}. Add a buying exchange rate from {0} to {1} dated on or before {2}.")
			.format(source, target, frappe.format(on_date, {"fieldtype": "Date"}))
		)
	return flt(rate)
