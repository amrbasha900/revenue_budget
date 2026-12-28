"""Split a monthly expense into shares by a factor the accountant chose for it.

Shares prepared outside the system stay the default (`From File`). Any other basis is a decision made on
the expense line itself: the system never picks one, and never fills a missing factor with a guess. An
expense whose factor is incomplete gets no shares at all and says why, so the plan cannot be approved.
"""

import frappe
from frappe import _
from frappe.utils import cstr, flt

from revenue_budget.budget_utils import allocate, item_defaults, money

FROM_FILE = "From File"
LABOUR_HOURS, MACHINE_HOURS, PRODUCTION_QTY = "Labour Hours", "Machine Hours", "Production Quantity"
SOLD_QTY, SOLD_WEIGHT, NET_SALES = "Sold Quantity", "Sold Weight", "Net Sales Value"
HOURS = {LABOUR_HOURS: "labour_hours", MACHINE_HOURS: "machine_hours"}
# Factory cost follows what was made; selling cost follows what was sold.
ALLOWED = {
	"ELIGIBLE_CONVERSION": (FROM_FILE, LABOUR_HOURS, MACHINE_HOURS, PRODUCTION_QTY),
	"SELLING": (FROM_FILE, SOLD_QTY, SOLD_WEIGHT, NET_SALES),
}
BASES = {name.lower(): name for names in ALLOWED.values() for name in names}


class Incomplete(Exception):
	"""The factor of an expense cannot be used yet. The message is shown on the expense line."""


def basis_of(text):
	"""The basis a user or a file wrote, `From File` when nothing was written, None when it is unknown."""
	text = " ".join(cstr(text).replace("_", " ").split()).lower()
	return BASES.get(text) if text else FROM_FILE


def is_automatic(total):
	return basis_of(total.get("allocation_basis")) not in (FROM_FILE, None)


def shares_of(total, items, sales, company, precision):
	"""The shares of one automatic expense: an item each for factory cost, a sales line each for selling cost."""
	amount = money(flt(total.monthly_amount) - flt(total.retained_amount), precision)
	if not amount:
		return []
	if total.treatment == "SELLING":
		targets = _sales_targets(total.allocation_basis, items, sales)
	else:
		targets = _item_targets(total.allocation_basis, items, company)
	basis_total = sum(target.basis_qty for target in targets)
	if basis_total <= 0:
		raise Incomplete(_("The total of {0} is zero, so there is nothing to split by.").format(_(total.allocation_basis)))
	split = allocate(amount, [(target.key, target.basis_qty) for target in targets], precision)
	shares = []
	for target in targets:
		if split[target.key]:
			shares.append(
				frappe._dict(
					target.share, share_id=f"{total.line_id}-{target.key}", source_line_id=total.line_id, amount=split[target.key],
					is_calculated=1, basis_qty=target.basis_qty, basis_total=basis_total,
				)
			)
	return shares


def _item_targets(basis, items, company):
	items = [row for row in items if not row.exclude_from_allocation]
	field = HOURS.get(basis)
	if field:
		_refuse(
			_("Items produced this month with no {0}: {1}. Enter the hours, or exclude the item from allocation."),
			basis, [row.item_code for row in items if flt(row.production_qty) > 0 and flt(row.get(field)) <= 0],
		)
		_refuse(
			_("Items with {0} and no production this month: {1}."),
			basis, [row.item_code for row in items if flt(row.production_qty) <= 0 and flt(row.get(field)) > 0],
		)
	producing = [row for row in items if flt(row.production_qty) > 0]
	if not field:
		_one_unit(producing)
	targets = []
	for row in producing:
		item = frappe.get_cached_value("Item", row.item_code, ["item_group", "brand"], as_dict=True)
		targets.append(
			frappe._dict(
				key=row.item_code, basis_qty=flt(row.get(field or "production_qty")),
				share=dict(
					item_code=row.item_code, stock_uom=row.stock_uom, quantity_basis="GOOD_OUTPUT", quantity=flt(row.production_qty),
					receiving_cost_center=item_defaults(row.item_code, company, item.item_group, item.brand).cost_center,
				),
			)
		)
	return targets


def _sales_targets(basis, items, sales):
	stock_uom = {row.item_code: row.stock_uom for row in items}
	# A line returned in full, or worth nothing, carries none of the expense.
	lines = [line for line in sales if flt(line.final_base if basis == NET_SALES else line.net_qty) > 0]
	if basis == SOLD_QTY:
		_one_unit([frappe._dict(stock_uom=stock_uom[line.item_code]) for line in lines])
	weights = _unit_weights({line.item_code for line in lines}) if basis == SOLD_WEIGHT else {}
	targets = []
	for line in lines:
		if basis == NET_SALES:
			factor = flt(line.final_base)
		else:
			factor = flt(line.net_qty) * (weights[line.item_code] if weights else 1)
		targets.append(
			frappe._dict(
				key=line.sales_row_id, basis_qty=factor,
				share=dict(
					item_code=line.item_code, stock_uom=stock_uom[line.item_code],
					quantity_basis="SALES_VALUE" if basis == NET_SALES else "DIRECT_SALE",
					quantity=0 if basis == NET_SALES else flt(line.net_qty), receiving_cost_center=line.product_cost_center,
					sales_row_id=line.sales_row_id, customer=line.customer, sales_channel=line.sales_channel,
				),
			)
		)
	return targets


def _unit_weights(item_codes):
	"""Weight of one stock unit of each item, all in the same weight unit."""
	from erpnext.stock.doctype.item.item import get_uom_conv_factor

	rows = frappe.get_all(
		"Item", filters={"name": ["in", sorted(item_codes) or [""]]}, fields=["name", "weight_per_unit", "weight_uom"], order_by="name asc"
	)
	_refuse(
		_("Items sold this month with no weight for {0}: {1}. Set Weight Per Unit and Weight UOM on the item."),
		SOLD_WEIGHT, [row.name for row in rows if flt(row.weight_per_unit) <= 0 or not row.weight_uom],
	)
	common = min((row.weight_uom for row in rows), default=None)
	factors = {uom: flt(get_uom_conv_factor(uom, common)) for uom in {row.weight_uom for row in rows}}
	unknown = sorted(uom for uom, factor in factors.items() if factor <= 0)
	if unknown:
		raise Incomplete(_("No conversion factor to {0} from these weight units: {1}.").format(common, ", ".join(unknown)))
	return {row.name: flt(row.weight_per_unit) * factors[row.weight_uom] for row in rows}


def _one_unit(rows):
	units = sorted({cstr(row.stock_uom) for row in rows})
	if len(units) > 1:
		raise Incomplete(_("Quantities in different units cannot be added: {0}. Choose another basis, or From File.").format(", ".join(units)))


def _refuse(message, basis, item_codes):
	if item_codes:
		raise Incomplete(message.format(_(basis), ", ".join(sorted(item_codes))))
