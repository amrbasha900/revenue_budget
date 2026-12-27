"""Approved sales lines for the margin report, limited to the budgets the user may read."""

import frappe
from frappe import _
from frappe.utils import cint, escape_html, flt
from frappe.utils.nestedset import get_descendants_of

from revenue_budget.budget_utils import MONTHS, get_settings
from revenue_budget.permissions import ACTIVE, permitted_budget_query

# Sales figure and quantity of each basis. Both sides of a margin must cover the same units, so a basis
# that is taken before returns also carries the material cost of the returned units.
SALES_BASES = {
	"Net Sales": ("planned_final_net_revenue_base", True),
	"After Line Discount": ("planned_net_revenue_base", False),
	"Before Discounts": (None, False),
}
CONTENT_LABELS = {"item_content_field": "Item Content", "content_description_field": "Content Description"}


def fiscal_months(fiscal_year, from_month=None, to_month=None):
	"""Month positions (0 = January) of the selected range, in the order of the fiscal year."""
	start = frappe.get_cached_value("Fiscal Year", fiscal_year, "year_start_date")
	order = [(start.month - 1 + offset) % 12 for offset in range(12)]
	first = order.index(MONTHS.index(from_month)) if from_month else 0
	last = order.index(MONTHS.index(to_month)) if to_month else 11
	if first > last:
		frappe.throw(_("From Month must not come after To Month in the fiscal year."))
	return order[first : last + 1]


def item_groups(names):
	groups = set()
	for name in names:
		frappe.has_permission("Item Group", "read", doc=name, throw=True)
		groups.update([name, *get_descendants_of("Item Group", name)])
	return sorted(groups)


def sales_lines(filters, months):
	"""One row per customer, item and month, in stock units and company currency."""
	parents = {
		"company": filters.company, "fiscal_year": filters.fiscal_year,
		"budget_month": ["in", [MONTHS[month] for month in months]], **ACTIVE,
	}
	for key in ("customer", "customer_category"):
		if filters[key]:
			parents[key] = ["in", filters[key]]
	if filters.channel != "All":
		parents["is_export"] = cint(filters.channel == "Export")
	query = permitted_budget_query(parents, ("name", "customer", "customer_category", "budget_month", "exchange_rate"))

	conditions, params = ["line.planned_qty <> 0"], {}
	group = "COALESCE(NULLIF(line.item_group, ''), item.item_group, '')"
	if filters.finished_item:
		conditions.append("line.item_code IN %(items)s")
		params["items"] = tuple(filters.finished_item)
	if filters.finished_item_group:
		conditions.append(f"{group} IN %(groups)s")
		params["groups"] = tuple(item_groups(filters.finished_item_group))
	column, after_returns = SALES_BASES[filters.sales_basis]
	gross = "line.planned_gross_revenue * COALESCE(NULLIF(b.exchange_rate, 0), 1)"
	sales = f"line.{column}" if column else gross
	returned = "COALESCE(line.planned_return_quantity, 0)" if after_returns else "0"
	rows = frappe.db.sql(
		f"""
		SELECT b.customer, c.customer_name, COALESCE(b.customer_category, '') AS customer_category, b.budget_month,
			line.item_code AS item, MAX(line.item_name) AS item_name, {group} AS item_group,
			COALESCE(NULLIF(line.uom, ''), item.stock_uom) AS uom, item.stock_uom,
			SUM(line.planned_qty - {returned}) AS qty, SUM({gross}) AS gross, SUM(COALESCE({sales}, 0)) AS sales
		FROM ({query}) b
		JOIN `tabRevenue Budget Item` line ON line.parent = b.name
			AND line.parenttype = 'Customer Revenue Budget' AND line.parentfield = 'items'
		LEFT JOIN `tabItem` item ON item.name = line.item_code
		LEFT JOIN `tabCustomer` c ON c.name = b.customer
		WHERE {" AND ".join(conditions)}
		GROUP BY b.customer, c.customer_name, customer_category, b.budget_month, line.item_code, {group},
			COALESCE(NULLIF(line.uom, ''), item.stock_uom), item.stock_uom
		""",
		params,
		as_dict=True,
	)
	_to_stock_units(rows)
	for row in rows:
		row.month = MONTHS.index(row.budget_month)
		row.gross, row.sales = flt(row.gross), flt(row.sales)
	return rows


def _to_stock_units(rows):
	"""Budget lines are saved in the stock UOM; this covers items whose stock UOM changed afterwards."""
	changed = {row.item for row in rows if row.uom != row.stock_uom}
	factors = {}
	if changed:
		for entry in frappe.get_all(
			"UOM Conversion Detail", filters={"parent": ["in", sorted(changed)], "parenttype": "Item"},
			fields=["parent", "uom", "conversion_factor"],
		):
			factors.setdefault((entry.parent, entry.uom), set()).add(flt(entry.conversion_factor))
	for row in rows:
		row.qty = flt(row.qty)
		if row.uom == row.stock_uom:
			continue
		found = factors.get((row.item, row.uom), set())
		if len(found) != 1 or min(found) <= 0:
			frappe.throw(
				_("Missing or conflicting stock UOM conversion for budget item {0}.").format(escape_html(row.item))
			)
		row.qty *= next(iter(found))


def content_fields():
	"""Item fields that hold the content of one unit and its unit, from the settings or found by label."""
	settings, meta = get_settings(), frappe.get_meta("Item")
	found = {}
	for key, label in CONTENT_LABELS.items():
		chosen = settings.get(key)
		if chosen and meta.has_field(chosen):
			found[key] = chosen
			continue
		found[key] = next((field.fieldname for field in meta.fields if (field.label or "").strip().lower() == label.lower()), None)
	return found["item_content_field"], found["content_description_field"]


def item_contents(codes):
	"""{item: (content of one stock unit, its unit)}. An item with no positive content is left out."""
	content, description = content_fields()
	if not content or not codes:
		return {}
	fields = ["name", f"`{content}` as content"]
	if description:
		fields.append(f"`{description}` as unit")
	rows = frappe.get_all("Item", filters={"name": ["in", sorted(codes)]}, fields=fields)
	return {
		row.name: (flt(row.content), str(row.get("unit") or "").strip() or _("Unspecified"))
		for row in rows if flt(row.content) > 0
	}
