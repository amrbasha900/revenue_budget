from collections import defaultdict
from html import escape

import frappe
from frappe import _
from frappe.utils import getdate

from revenue_budget.revenue_budget.report.mix_common import MONTHS

from .budget import get_budget_rows, item_groups_in
from .requirements import InvalidBOM, MaterialRequirements, ReportTooLarge, compile_recipes, zeros
from .sources import load_bom_data, load_stock

from revenue_budget.material_prices import default_price_list, price_list_rates


VIEWS = ("BOM Tree", "Raw Material", "Finished Item", "Customer Category", "Finished Item Group", "Raw Material Group")
DISPLAYS = ("Quantity and Value", "Quantity", "Value")
RATE_SOURCES = ("BOM", "Stock Valuation", "Price List")


def report_filters(filters):
    if isinstance(filters, str):
        filters = frappe.parse_json(filters)
    if not isinstance(filters, dict):
        frappe.throw(_("Company and Fiscal Year are required."))
    result = frappe._dict()
    for key in ("company", "fiscal_year", "finished_item", "finished_item_group", "customer_category",
                "raw_material", "raw_material_group"):
        value = filters.get(key)
        if value is not None and not isinstance(value, str):
            frappe.throw(_("Invalid report filter {0}").format(key))
        result[key] = value or None
    if not result.company or not result.fiscal_year:
        frappe.throw(_("Company and Fiscal Year are required."))
    for key, choices in (("view", VIEWS), ("display", DISPLAYS), ("rate_source", RATE_SOURCES)):
        result[key] = filters.get(key) or choices[0]
        if result[key] not in choices:
            frappe.throw(_("Invalid report filter {0}").format(key))
    result.show_stock = filters.get("show_stock") in (1, "1", True)
    result.show_monthly_share = filters.get("show_monthly_share") in (1, "1", True)
    return result


def planned_prices(lines, company, on_date, currency):
    """Rates of the terminal materials from the company's price list in the settings, shaped like the stock rates."""
    price_list = default_price_list(company)
    if not price_list:
        frappe.throw(_("Set the Material Price List of company {0} in Revenue Budget Settings to use the Price List cost source.")
                     .format(escape(company)))
    codes = {line["item_code"] for line in lines if not line["bom_no"]}
    return {code: {"rate": rate} for code, rate in price_list_rates(price_list, codes, on_date, currency).items()}


def get_columns(filters, start_month):
    def column(key, label, width, fieldtype="Data"):
        result = dict(fieldname=key, label=label, fieldtype=fieldtype, width=width)
        if fieldtype == "Currency":
            result["options"] = "currency"
        return result

    columns = [
        column("label", _("Item / Group"), 285),
        column("item_name", _("Item Name"), 200),
        column("uom", _("Stock UOM"), 85),
    ]
    if filters.rate_source in ("Stock Valuation", "Price List"):
        label = _("Unit Valuation Rate") if filters.rate_source == "Stock Valuation" else _("Unit Price")
        rate_column = column("valuation_rate", label, 150, "Currency")
        rate_column["precision"] = 6
        columns.append(rate_column)
    if filters.show_stock:
        columns.append(column("stock_qty", _("Current Stock Qty"), 140, "Float"))
    measures = []
    if filters.display != "Value":
        measures.append(("qty", _("Qty"), "Float"))
        columns.append(column("total_qty", _("Annual Qty"), 125, "Float"))
    if filters.display != "Quantity":
        measures.append(("value", _("Value"), "Currency"))
        columns.append(column("total_value", _("Annual Material Cost"), 165, "Currency"))
    if filters.show_monthly_share:
        measures.append(("share", _("Cost Share %"), "Percent"))
    for offset in range(12):
        index = (start_month - 1 + offset) % 12
        for key, label, fieldtype in measures:
            columns.append(column(f"{key}_{index + 1}", f"{_(MONTHS[index])} · {label}", 133, fieldtype))
    return columns


def warning(message, codes, limit=10):
    sample = sorted(codes)[:limit]
    if len(codes) > len(sample):
        sample.append("…")
    return escape(_(message).format(len(codes), ", ".join(sample)))


def monthly_material_costs(rows, roots, recipes):
    # One cost per budgeted finished unit includes all its leaves exactly once.
    totals = zeros()
    for row in rows:
        if row.finished_item not in roots or not row.qty:
            continue
        month = MONTHS.index(row.budget_month)
        cost = recipes[roots[row.finished_item]].full_unit_cost
        if cost is None:
            totals[month] = None
        elif totals[month] is not None:
            totals[month] += float(row.qty) * cost
    return totals


def execute(filters=None):
    filters = report_filters(filters)
    rows = get_budget_rows(filters)
    frappe.has_permission("Fiscal Year", "read", doc=filters.fiscal_year, throw=True)
    start = frappe.db.get_value("Fiscal Year", filters.fiscal_year, "year_start_date")
    columns = get_columns(filters, getdate(start).month)
    if not rows:
        return columns, [], None

    month_rows = rows
    if filters.show_monthly_share and (filters.finished_item or filters.finished_item_group or filters.customer_category):
        month_rows = get_budget_rows({"company": filters.company, "fiscal_year": filters.fiscal_year})
    stock_cost = filters.rate_source == "Stock Valuation"
    list_cost = filters.rate_source == "Price List"
    need_cost = stock_cost or filters.display != "Quantity" or filters.show_monthly_share
    currency = frappe.db.get_value("Company", filters.company, "default_currency")
    items, roots, boms = load_bom_data(filters.company, {r.finished_item for r in month_rows},
                                       include_cost=need_cost and not (stock_cost or list_cost), currency=currency)
    raw_groups = set(item_groups_in(filters.raw_material_group)) if filters.raw_material_group else None
    lines = [line for bom in boms.values() for line in bom["components"]]
    assembly = filters.raw_material if any(
        line["bom_no"] and line["item_code"] == filters.raw_material for line in lines
    ) else None
    stock = {}
    if filters.show_stock or stock_cost:
        # Valuation needs only terminal materials, and a chosen assembly is valued from all of its own. An on-hand column can also display assemblies.
        codes = set(items) if filters.show_stock else {
            p["item_code"] for p in lines
            if not p["bom_no"] and (filters.show_monthly_share or assembly or (
                (not filters.raw_material or p["item_code"] == filters.raw_material)
                and (raw_groups is None or items[p["item_code"]]["item_group"] in raw_groups)
            ))
        }
        stock = load_stock(filters.company, codes, include_rate=stock_cost)

    demand = defaultdict(zeros)
    missing = {r.finished_item for r in month_rows if r.finished_item in items and r.finished_item not in roots}
    for row in rows:
        code = row.finished_item
        if code not in roots:
            continue
        group = None
        if filters.view == "Finished Item":
            group = code
        elif filters.view == "Finished Item Group":
            group = row.finished_item_group
        elif filters.view == "Customer Category":
            group = row.customer_category
        demand[(group, code)][MONTHS.index(row.budget_month)] += float(row.qty)

    try:
        rates = stock
        if list_cost:
            rates = planned_prices(lines, filters.company, start, currency) if need_cost else {}
        recipes, unpriced = compile_recipes(boms, items, filters.raw_material, raw_groups, rates,
                                            stock_cost or list_cost, need_cost, full_cost=filters.show_monthly_share)
        month_costs = monthly_material_costs(month_rows, roots, recipes) if filters.show_monthly_share else None
        report = MaterialRequirements(filters, items, roots, recipes, stock, currency, _("Unassigned"), month_costs,
                                      assembly, prices=rates if list_cost else None)
        result = report.tree(demand) if filters.view == "BOM Tree" else report.grouped(demand)
    except InvalidBOM as error:
        frappe.throw(_("Cannot expand BOM {0}. Check its quantities, component links, permissions and cycles.")
                     .format(escape(str(error))))
    except ReportTooLarge:
        frappe.throw(_("Too many report rows. Choose an item, category or group, or use the Raw Material view."))

    messages = []
    if missing:
        messages.append(warning("Finished items excluded from quantities, costs and monthly shares because they have no "
                                "accessible active default BOM ({0}): {1}", missing, limit=None))
    defaulted = {line["item_code"] for line in lines if line.get("default_bom")}
    if defaulted:
        messages.append(warning("Components with no BOM linked in their parent BOM, expanded using their default BOM "
                                "({0}): {1}", defaulted))
    looping = {line["item_code"] for line in lines if line.get("loop")}
    if looping:
        messages.append(warning("Components kept as raw materials because their default BOM loops back to the "
                                "product that uses them ({0}): {1}", looping))
    if unpriced:
        messages.append(warning("Materials without a usable rate ({0}). Affected costs are blank. Items: {1}", unpriced))
    if month_costs is not None and None in month_costs:
        months = ", ".join(_(month) for month, cost in zip(MONTHS, month_costs) if cost is None)
        messages.append(escape(_("Monthly cost shares are blank where the total material cost is incomplete: {0}").format(months)))
    return columns, result, "<br>".join(messages) or None


@frappe.whitelist(methods=["GET"])
@frappe.read_only()
def preview(filters):
    """Desk entry point that works without registering a Report record."""
    columns, rows, message = execute(filters)
    return {"columns": columns, "result": rows, "message": message}
