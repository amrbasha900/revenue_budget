"""Physical yield for single-mass recipes, separate from costing and rates."""

from decimal import Decimal

import frappe
from frappe import _
from frappe.utils import cint

KG = {
	"kg": Decimal(1),
	"kilogram": Decimal(1),
	"g": Decimal("0.001"),
	"gram": Decimal("0.001"),
	"mg": Decimal("0.000001"),
	"milligram": Decimal("0.000001"),
	"tonne": Decimal(1000),
	"metric ton": Decimal(1000),
}


def kilograms(qty, uom):
	factor = KG.get((uom or "").strip().lower())
	if not factor or qty in (None, ""):
		return None
	return Decimal(str(qty)) * factor


def gap_kg(bom, digits):
	"""A BOM's quantity already includes process loss. Net good yield is quantity minus loss."""
	gross = kilograms(bom.quantity, bom.uom)
	if gross is None or not bom.get("items"):
		return None
	gap = -gross
	for name, sign in (("items", 1), ("scrap_items", -1)):
		for row in bom.get(name) or []:
			if name == "items" and row.get("is_stock_item") == 0:
				continue
			mass = kilograms(row.get("stock_qty"), row.get("stock_uom"))
			if mass is None:
				# No assumed density, package weight or count-to-mass conversion.
				return None
			gap += sign * mass
	return round(gap, digits)


def problem(bom):
	precision = frappe.get_precision("BOM", "quantity")
	gap = gap_kg(bom, precision if precision is not None else 5)
	if gap:
		return _(
			"BOM {0}: input less gross output and scrap is {1} kg. Review stock quantities, "
			"co-products and loss. The BOM quantity already includes process loss."
		).format(frappe.utils.escape_html(bom.name or bom.item), format(gap, "f"))


def validate(doc, method=None):
	from revenue_budget.budget_utils import company_settings

	if not doc.company or not cint(company_settings(doc.company).require_bom_mass_balance):
		return
	message = problem(doc)
	if message:
		if doc.docstatus == 1:
			frappe.throw(message)
		frappe.msgprint(message, indicator="orange", title=_("Check BOM mass balance"))


def check_cost_plan(doc):
	"""Recheck the actual BOM selected by the server, including pre-existing submitted recipes."""
	from revenue_budget.budget_utils import company_settings

	if not cint(company_settings(doc.company).require_bom_mass_balance):
		return
	for name in sorted({row.bom for row in doc.items if row.get("bom")}):
		if message := problem(frappe.get_doc("BOM", name)):
			frappe.throw(message)
