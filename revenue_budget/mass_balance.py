"""Optional, company-specific checks of physical BOM yield, separate from costing."""

from decimal import Decimal, InvalidOperation

import frappe
from frappe import _

OFF = "Off"
WARN = "Warn Only"
BLOCK = "Block Submission"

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


def company_mode(company):
	from revenue_budget.budget_utils import company_settings

	if not company:
		return OFF
	mode = company_settings(company).require_bom_mass_balance
	# Also read the previous checkbox during an upgrade or from an old cache.
	if mode in (1, "1", BLOCK):
		return BLOCK
	return WARN if mode == WARN else OFF


def unit_key(uom):
	return (uom or "").strip().casefold()


def mass_factors():
	"""Use the site's Mass conversions to/from Kg once per document, not once per line."""
	factors = KG.copy()
	for row in frappe.get_all(
		"UOM Conversion Factor",
		filters={"category": "Mass"},
		fields=["from_uom", "to_uom", "value"],
	):
		source, target = unit_key(row.from_uom), unit_key(row.to_uom)
		try:
			value = Decimal(str(row.value or 0))
		except InvalidOperation:
			continue
		if not value.is_finite() or value <= 0:
			continue
		if source in ("kg", "kilogram"):
			unit, factor = target, 1 / value
		elif target in ("kg", "kilogram"):
			unit, factor = source, value
		else:
			continue
		if not unit or unit in KG:
			continue
		# Conflicting definitions cannot support a blocking decision.
		factors[unit] = factor if factors.get(unit, factor) == factor else None
	return factors


def kilograms(qty, uom, factors):
	factor = factors.get(unit_key(uom))
	if not factor or qty in (None, ""):
		return None
	return Decimal(str(qty)) * factor


def gap_kg(bom, digits, factors=None):
	"""The gross BOM quantity already includes process loss. None means not comparable."""
	if factors is None:
		factors = KG
	gross = kilograms(bom.quantity, bom.uom, factors)
	if gross is None or not bom.get("items"):
		return None
	gap = -gross
	has_input = False
	for name, sign in (("items", 1), ("scrap_items", -1)):
		for row in bom.get(name) or []:
			if name == "items":
				if row.get("is_stock_item") == 0:
					continue
				has_input = True
			# ERPNext has applied the item's conversion factor to stock_qty already.
			mass = kilograms(row.get("stock_qty"), row.get("stock_uom"), factors)
			if mass is None:
				# Do not treat a litre or a unit count as a mass, or drop it from the total.
				return None
			gap += sign * mass
	return round(gap, digits) if has_input else None


def problem(bom, factors):
	precision = frappe.get_precision("BOM", "quantity")
	gap = gap_kg(bom, precision if precision is not None else 5, factors)
	if gap:
		return _(
			"BOM {0}: input less gross output and scrap is {1} kg. Review stock quantities, "
			"co-products and loss. The BOM quantity already includes process loss."
		).format(frappe.utils.escape_html(bom.name or bom.item), format(gap, "f"))


def notify(message, *, block):
	if block:
		frappe.throw(message)
	else:
		frappe.msgprint(message, indicator="orange", title=_("Check BOM mass balance"))


def validate(doc, method=None):
	mode = company_mode(doc.company)
	if mode == OFF:
		return
	if message := problem(doc, mass_factors()):
		notify(message, block=mode == BLOCK and doc.docstatus == 1)


def check_cost_plan(doc):
	"""At submission check each selected BOM once, including pre-existing submitted recipes."""
	mode = company_mode(doc.company)
	if mode == OFF:
		return
	names = sorted({row.bom for row in doc.items if row.get("bom")})
	if not names:
		return
	factors = mass_factors()
	messages = []
	for name in names:
		if message := problem(frappe.get_doc("BOM", name), factors):
			messages.append(message)
	if messages:
		notify("<br>".join(messages), block=mode == BLOCK)
