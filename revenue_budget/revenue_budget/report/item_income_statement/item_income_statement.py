"""Planned item income statement: quantity, sales, cost of goods sold by component, selling cost, profit before admin."""

import frappe
from frappe import _

from revenue_budget.item_income import UNALLOCATED, grouped, statement

LABELS = {
	"RAW": "Raw Materials", "PACK": "Packing", "LABOR": "Direct Labor", "POWER": "Power", "DEP": "Depreciation",
	"OPENING": "Opening Stock (Unidentified)", "FREIGHT": "Freight", "COMMISSION": "Commission",
}


def execute(filters=None):
	filters = frappe._dict(filters or {})
	if not frappe.has_permission("Customer Revenue Budget", "report"):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	for field in ("company", "fiscal_year", "budget_month"):
		if not filters.get(field):
			frappe.throw(_("Company, fiscal year and month are required."))
	view = filters.get("view") or "Item and Customer"
	data = statement(filters.company, filters.fiscal_year, filters.budget_month)
	currency = data.result["currency"]

	def money(fieldname, label):
		return {"fieldname": fieldname, "label": label, "fieldtype": "Currency", "options": "currency", "width": 130}

	columns = []
	if view in ("Item and Customer", "Item"):
		columns.append({"fieldname": "item_code", "label": _("Item"), "fieldtype": "Link", "options": "Item", "width": 150})
	if view in ("Item and Customer", "Customer"):
		columns.append({"fieldname": "customer", "label": _("Customer"), "fieldtype": "Link", "options": "Customer", "width": 170})
	if view == "Company":
		columns.append({"fieldname": "company", "label": _("Company"), "fieldtype": "Data", "width": 170})
	columns += [
		{"fieldname": "QTY", "label": _("Net Quantity"), "fieldtype": "Float", "width": 110},
		money("GROSS", _("Gross Sales")), money("DISCOUNT", _("Line Discount")), money("RETURNS", _("Returns")),
		money("COMMERCIAL_DISCOUNT", _("Agreement Discount")), money("NET", _("Net Sales")),
		*[money(key, _(LABELS.get(key, key.title()))) for key in data.components],
		money("COGS", _("Cost of Goods Sold")), money("GROSS_PROFIT", _("Gross Profit")),
		*[money(key, _(LABELS.get(key, key.title()))) for key in data.selling],
		money("PRE_ADMIN", _("Profit Before Admin")),
		{"fieldname": "ADMIN", "label": _("Admin Share"), "fieldtype": "Data", "width": 130},
		{"fieldname": "OPERATING_PROFIT", "label": _("Operating Profit"), "fieldtype": "Data", "width": 130},
		{"fieldname": "currency", "label": _("Currency"), "fieldtype": "Link", "options": "Currency", "hidden": 1},
	]
	rows = []
	# The admin share is entered and released by Financial Budget; it is not zero, it is not here yet.
	pending = _("Not available")
	for key, values in grouped(data, view).items():
		row = dict(values, currency=currency, ADMIN=pending, OPERATING_PROFIT=pending)
		if view == "Item and Customer":
			row.update(item_code=key[0], customer=key[1])
		elif view == "Item":
			row["item_code"] = key[0]
		elif view == "Customer":
			row["customer"] = key[0]
		else:
			row["company"] = filters.company
		for field in ("item_code", "customer"):
			if row.get(field) == UNALLOCATED:
				row[field] = _(UNALLOCATED)
		rows.append(row)
	message = None
	if data.result["issues"]:
		message = "<br>".join(f"{issue['severity']}: {issue['message']}" for issue in data.result["issues"][:20])
	return columns, rows, message
