"""Planned sales against direct material cost, by item and customer, with the BOM behind each cost.

The margin is what is left after raw and packing materials only. Labour, energy, depreciation and selling
cost are in the Item Income Statement.
"""

import frappe
from frappe import _
from frappe.utils import cint, escape_html, flt

from revenue_budget.budget_utils import MONTHS
from revenue_budget.revenue_budget.report.revenue_budget_material_requirements.requirements import (
	InvalidBOM,
	compile_recipes,
)
from revenue_budget.revenue_budget.report.revenue_budget_material_requirements.revenue_budget_material_requirements import (
	RATE_SOURCES,
	planned_prices,
)
from revenue_budget.revenue_budget.report.revenue_budget_material_requirements.sources import (
	load_bom_data,
	load_stock,
)

from .margin import (
	SORTS,
	VIEWS,
	FinishedItem,
	Rows,
	TooManyRows,
	boms_using,
	build_tree,
	rankings,
)
from .sales import SALES_BASES, fiscal_months, item_contents, sales_lines

REPORT = "Direct Material Margin"
CHANNELS = ("All", "Local", "Export")
# Monthly measure: key of the row field, column type.
MONTHLY = {
	"Direct Material Cost": ("cost", "Currency"),
	"Sales": ("sales", "Currency"),
	"Product Margin": ("margin", "Currency"),
	"Product Margin %": ("margin_percent", "Percent"),
	"Quantity": ("qty", "Float"),
	"Total Content": ("content", "Float"),
}
LISTS = ("finished_item", "finished_item_group", "customer", "customer_category", "raw_material")


def report_filters(filters):
	filters = frappe.parse_json(filters) if isinstance(filters, str) else filters
	if not isinstance(filters, dict) or not filters.get("company") or not filters.get("fiscal_year"):
		frappe.throw(_("Company and Fiscal Year are required."))
	result = frappe._dict()

	def invalid(key):
		frappe.throw(_("Invalid report filter {0}").format(key))

	for key in ("company", "fiscal_year", "from_month", "to_month"):
		value = filters.get(key) or None
		if value is not None and not isinstance(value, str):
			invalid(key)
		result[key] = value
	for key in ("from_month", "to_month"):
		if result[key] and result[key] not in MONTHS:
			invalid(key)
	for key in (*LISTS, "monthly"):
		value = filters.get(key) or []
		value = [value] if isinstance(value, str) else value
		if not isinstance(value, list) or not all(isinstance(entry, str) for entry in value):
			invalid(key)
		result[key] = value
	if not set(result.monthly).issubset(MONTHLY):
		invalid("monthly")
	# "Name" is the plain alphabetical order.
	for key, choices in (
		("view", VIEWS), ("sales_basis", SALES_BASES), ("rate_source", ("Price List", *RATE_SOURCES)),
		("channel", CHANNELS), ("sort_by", (*SORTS, "Name")),
	):
		result[key] = filters.get(key) or next(iter(choices))
		if result[key] not in choices:
			invalid(key)
	result.show_bom = cint(filters.get("show_bom"))
	return result


def load(filters):
	"""Everything the table, the cards and the rankings are built from."""
	frappe.has_permission("Customer Revenue Budget", "report", throw=True)
	frappe.has_permission("Company", "read", doc=filters.company, throw=True)
	frappe.has_permission("Fiscal Year", "read", doc=filters.fiscal_year, throw=True)
	months = fiscal_months(filters.fiscal_year, filters.from_month, filters.to_month)
	currency = frappe.get_cached_value("Company", filters.company, "default_currency")
	data = frappe._dict(filters=filters, months=months, currency=currency, products={}, materials={}, recipes={},
						unpriced=set(), zero_priced=set(), no_bom=set())
	data.lines = sales_lines(filters, months)
	if not data.lines:
		return data

	from_bom = filters.rate_source == "BOM"
	data.materials, roots, boms = load_bom_data(
		filters.company, {row.item for row in data.lines}, include_cost=from_bom, currency=currency
	)
	parts = [line for bom in boms.values() for line in bom["components"]]
	rates = {}
	if filters.rate_source == "Price List":
		start = frappe.get_cached_value("Fiscal Year", filters.fiscal_year, "year_start_date")
		rates = planned_prices(parts, filters.company, start, currency)
	elif not from_bom:
		rates = load_stock(filters.company, {line["item_code"] for line in parts if not line["bom_no"]})
	try:
		data.recipes, _unpriced = compile_recipes(boms, data.materials, None, None, rates, not from_bom, True)
	except InvalidBOM as error:
		frappe.throw(
			_("Cannot expand BOM {0}. Check its quantities, component links, permissions and cycles.").format(
				escape_html(str(error))
			)
		)
	if filters.raw_material:
		using = boms_using(data.recipes, set(filters.raw_material))
		data.lines = [row for row in data.lines if roots.get(row.item) in using]

	contents = item_contents({row.item for row in data.lines})
	for row in data.lines:
		if row.item in data.products:
			continue
		bom = roots.get(row.item)
		content, unit = contents.get(row.item, (None, None))
		data.products[row.item] = FinishedItem(
			code=row.item, name=row.item_name or row.item, group=row.item_group, uom=row.stock_uom, content=content,
			content_unit=unit, bom=bom, unit_cost=data.recipes[bom].unit_cost if bom else None,
		)
	data.no_bom = {code for code, item in data.products.items() if not item.bom}
	used = _reachable(data.recipes, {item.bom for item in data.products.values() if item.bom})
	for name in used:
		for part in data.recipes[name].parts:
			if not part.child and part.rate is None:
				data.unpriced.add(part.item)
			elif not part.child and not part.rate:
				data.zero_priced.add(part.item)
	return data


def _reachable(recipes, roots):
	found, pending = set(), list(roots)
	while pending:
		name = pending.pop()
		if name not in found:
			found.add(name)
			pending.extend(part.child for part in recipes[name].parts if part.child)
	return found


def get_columns(data, has_uncosted):
	filters = data.filters

	def column(fieldname, label, width=190, fieldtype="Currency", **more):
		result = dict(fieldname=fieldname, label=label, fieldtype=fieldtype, width=width, **more)
		if fieldtype == "Currency":
			result["options"] = "currency"
		return result

	columns = [
		column("label", _("Item / Customer"), 190, "Data"), column("name", _("Name"), 190, "Data"),
		column("qty", _("Net Quantity") if SALES_BASES[filters.sales_basis][1] else _("Quantity"), 130, "Float"),
		column("uom", _("Stock UOM"), 70, "Data"),
		column("content_per_unit", _("Content per Unit"), 115, "Float"), column("content", _("Total Content"), 135, "Float"),
		column("content_unit", _("Content Unit"), 80, "Data"),
	]
	columns += [
		column("sales", _(filters.sales_basis)),
		column("cost", _("Direct Material Cost")),
		column("margin", _("Product Margin")),
		column("margin_percent", _("Product Margin %"), 120, "Percent"),
		column("cost_percent", _("Material Cost % of Sales"), 150, "Percent"),
	]
	if has_uncosted:
		columns.append(column("uncosted_sales", _("Sales Without Material Cost")))
	if filters.sales_basis != "Before Discounts":
		columns += [column("gross_sales", _("Gross Sales")), column("deductions", _("Discounts and Returns"))]
	if filters.show_bom and "item" in VIEWS[filters.view]:
		columns += [
			column("qty_per_unit", _("Material Quantity per Unit"), 160, "Float", precision=4),
			column("material_rate", _("Material Unit Price"), 135, precision=4),
			column("cost_share", _("Share of Material Cost %"), 150, "Percent"),
		]
	columns += [
		column("unit_cost", _("Material Cost per Unit"), 150, precision=4),
		column("sales_per_content", _("Sales per Content Unit"), 150, precision=4),
		column("cost_per_content", _("Material Cost per Content Unit"), 185, precision=4),
		column("margin_per_content", _("Margin per Content Unit"), 160, precision=4),
	]
	for month in data.months:
		for label in filters.monthly:
			key, fieldtype = MONTHLY[label]
			columns.append(column(f"{key}_{month + 1}", f"{_(MONTHS[month])} · {_(label)}", 190, fieldtype))
	columns.append(column("currency", _("Currency"), 80, "Link", options="Currency", hidden=1))
	return columns


def names(data):
	return {
		"item": {code: item.name for code, item in data.products.items()},
		"customer": {row.customer: row.customer_name for row in data.lines},
		"item_group": {"": _("Unassigned")}, "customer_category": {"": _("Unassigned")},
	}


def get_messages(data):
	def listed(message, codes, limit=10):
		sample = sorted(codes)[:limit] + (["…"] if len(codes) > limit else [])
		return escape_html(_(message).format(len(codes), ", ".join(sample)))

	messages = [escape_html(_("Product Margin is sales less raw and packing materials only. Labour, energy, depreciation and selling cost are not in it."))]
	if data.filters.show_bom and "item" not in VIEWS[data.filters.view]:
		messages.append(escape_html(_("Choose a view that includes items to open their BOM.")))
	if data.no_bom:
		messages.append(listed("Items with no accessible active default BOM ({0}). Their margin is blank: {1}", data.no_bom))
	if data.unpriced:
		messages.append(listed("Materials with no price ({0}). The margin of the items that use them is blank: {1}", data.unpriced))
	if data.zero_priced:
		messages.append(listed("Materials priced at zero ({0}). The cost of the items that use them may be too low: {1}", data.zero_priced))
	return "<br>".join(messages)


def get_cards(root, currency):
	total = root.figures.summary()
	costed_sales = total["sales"] - total["uncosted_sales"]

	def money(value, label, indicator="blue"):
		return dict(value=value, label=label, datatype="Currency", currency=currency, indicator=indicator)

	cards = [money(total["sales"], _("Sales"))]
	if total["cost"] is not None:
		positive = "green" if total["margin"] >= 0 else "red"
		cards += [money(total["cost"], _("Direct Material Cost"), "orange"), money(total["margin"], _("Product Margin"), positive)]
		if total["margin_percent"] is not None:
			cards.append(dict(value=total["margin_percent"], label=_("Product Margin %"), datatype="Percent", indicator=positive))
	if total["sales"]:
		covered = 100 * costed_sales / total["sales"]
		cards.append(dict(value=covered, label=_("Sales With Known Material Cost"), datatype="Percent",
						  indicator="green" if not root.figures.uncosted else "red"))
	return cards


def content_totals(data):
	"""Total content by unit: filters, kilograms and litres are never added together."""
	totals = {}
	for row in data.lines:
		item = data.products[row.item]
		if item.content is not None:
			totals[item.content_unit] = totals.get(item.content_unit, 0.0) + row.qty * item.content
	return sorted(totals.items(), key=lambda entry: -entry[1])


def get_chart(root, data):
	def values(measure):
		return [flt(root.figures.month_values(measure)[month], 2) for month in data.months]

	datasets = [{"name": _("Sales"), "values": values("sales")}]
	if root.figures.costed:
		datasets += [{"name": _("Direct Material Cost"), "values": values("cost")}, {"name": _("Product Margin"), "values": values("margin")}]
	return {
		"data": {"labels": [_(MONTHS[month]) for month in data.months], "datasets": datasets},
		"type": "bar", "height": 260, "colors": ["#4C78A8", "#E08A3C", "#3B9C72"], "fieldtype": "Currency",
		"options": "currency", "currency": data.currency,
	}


def execute(filters=None):
	data = load(report_filters(filters))
	if not data.lines:
		return get_columns(data, False), [], None
	filters = data.filters
	levels = VIEWS[filters.view]
	root = build_tree(data.lines, data.products, levels)
	builder = Rows(
		data.products, data.recipes, data.materials, names(data), levels, [MONTHLY[label][0] for label in filters.monthly],
		data.months, filters.sort_by, filters.show_bom, data.currency,
	)
	try:
		rows = builder.build(root, _("Total"))
	except TooManyRows:
		frappe.throw(_("Too many report rows. Choose fewer items or customers, or hide the BOM."))
	cards = get_cards(root, data.currency)
	cards += [
		dict(value=value, label=_("Total Content: {0}").format(unit), datatype="Float", indicator="grey")
		for unit, value in content_totals(data)
	]
	return get_columns(data, bool(root.figures.uncosted)), rows, get_messages(data), get_chart(root, data), cards


@frappe.whitelist(methods=["GET", "POST"])
@frappe.read_only()
def get_rankings(filters):
	"""Best and worst items, customers and materials for the same filters as the table."""
	if not frappe.get_cached_doc("Report", REPORT).is_permitted():
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	data = load(report_filters(filters))
	if not data.lines:
		return {}
	result = rankings(data.lines, data.products, data.recipes)
	labels = names(data)
	for key, rows in result.items():
		for row in rows:
			if key == "materials":
				row["name"] = data.materials[row["code"]]["item_name"]
			else:
				row["name"] = labels["customer" if key == "customers" else "item"].get(row["code"]) or row["code"]
	return {"currency": data.currency, **result}
