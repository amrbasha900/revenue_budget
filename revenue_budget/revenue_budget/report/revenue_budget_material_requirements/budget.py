import frappe
from frappe import _
from frappe.utils import escape_html
from frappe.utils.nestedset import get_descendants_of


BUDGET = "Customer Revenue Budget"


def item_groups_in(group):
    """Return the selected Item Group and its readable descendants."""
    frappe.has_permission("Item Group", "read", doc=group, throw=True)
    return [group, *get_descendants_of("Item Group", group)]


def get_budget_rows(filters):
    """Monthly gross sales quantities in finished-item stock UOM, before BOM expansion."""
    required = ("company", "fiscal_year")
    optional = ("customer_category", "finished_item", "finished_item_group")
    for field in (*required, *optional):
        value = filters.get(field)
        if (field in required and not value) or (value is not None and not isinstance(value, str)):
            frappe.throw(_("Invalid report filter {0}").format(field))

    frappe.has_permission(BUDGET, "report", throw=True)
    frappe.has_permission(BUDGET, "read", throw=True)
    frappe.has_permission("Company", "read", doc=filters["company"], throw=True)

    parent_filters = {
        "company": filters["company"],
        "fiscal_year": filters["fiscal_year"],
        "docstatus": 1,
        "budget_status": "Active",
    }
    if filters.get("customer_category"):
        parent_filters["customer_category"] = filters["customer_category"]

    category_view = filters.get("view") == "Customer Category"
    group_view = filters.get("view") == "Finished Item Group"
    parent_fields = ["name", "budget_month"]
    if category_view:
        parent_fields.append("customer_category")
    # Keep the complete Frappe list permission query, including shared-only records.
    parents = frappe.get_list(
        BUDGET, filters=parent_filters, fields=parent_fields, order_by=None, limit_page_length=0, run=False
    )

    conditions = ["line.planned_qty <> 0"]
    params = {}
    if filters.get("finished_item"):
        conditions.append("line.item_code = %(finished_item)s")
        params["finished_item"] = filters["finished_item"]
    group = "COALESCE(NULLIF(line.item_group, ''), item.item_group)"
    if filters.get("finished_item_group"):
        conditions.append(f"{group} IN %(item_groups)s")
        params["item_groups"] = tuple(item_groups_in(filters["finished_item_group"]))

    # validate() stores the stock UOM on every budget line. For older budgets where the
    # item's stock UOM subsequently changed, use the item's current conversion for that UOM.
    # The scalar subquery only runs for changed UOMs and never multiplies a budget line.
    rows = frappe.db.sql(
        f"""
        SELECT finished_item, finished_item_group, customer_category, budget_month,
               CASE WHEN COUNT(stock_qty) = COUNT(*) THEN SUM(stock_qty) END AS qty
          FROM (
              SELECT line.item_code AS finished_item,
                     {group if group_view else "NULL"} AS finished_item_group,
                     {"b.customer_category" if category_view else "NULL"} AS customer_category,
                     b.budget_month,
                     line.planned_qty * CASE
                         WHEN COALESCE(NULLIF(line.uom, ''), item.stock_uom) = item.stock_uom THEN 1
                         ELSE (
                             SELECT CASE WHEN MIN(u.conversion_factor) = MAX(u.conversion_factor)
                                              AND MIN(u.conversion_factor) > 0
                                         THEN MIN(u.conversion_factor) END
                               FROM `tabUOM Conversion Detail` u
                              WHERE u.parent = line.item_code AND u.parenttype = 'Item'
                                AND u.parentfield = 'uoms' AND u.uom = line.uom
                         )
                     END AS stock_qty
                FROM ({parents.replace("%", "%%")}) b
                JOIN `tabRevenue Budget Item` line ON line.parent = b.name
                    AND line.parenttype = 'Customer Revenue Budget' AND line.parentfield = 'items'
                LEFT JOIN `tabItem` item ON item.name = line.item_code
               WHERE {" AND ".join(conditions)}
          ) demand
         GROUP BY finished_item, budget_month, finished_item_group, customer_category
        """,
        params,
        as_dict=True,
    )
    for row in rows:
        if row.qty is None:
            frappe.throw(
                _("Missing or conflicting stock UOM conversion for budget item {0}.").format(
                    escape_html(row.finished_item)
                )
            )
    return rows
