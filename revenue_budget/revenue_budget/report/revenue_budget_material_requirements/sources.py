"""Read the current BOM graph and warehouse balances for the requested items."""

from collections import defaultdict
from functools import lru_cache

import frappe
from frappe import _
from frappe.model import get_permitted_fields
from frappe.utils import escape_html, flt, now_datetime, nowdate


def _rows(doctype, field, values, fields, filters=(), **kwargs):
    # Bound the IN predicates. A shared subassembly is fetched once per report.
    keys = sorted(set(values))
    for start in range(0, len(keys), 500):
        yield from frappe.get_list(
            doctype,
            fields=list(fields),
            filters=[*filters, [doctype, field, "in", keys[start:start + 500]]],
            limit_page_length=0,
            order_by=f"`tab{doctype}`.`{field}`",
            **kwargs,
        )


def _items(codes):
    fields = ["name", "item_name", "item_group", "stock_uom", "variant_of"]
    items = {}
    for row in _rows("Item", "name", codes, fields):
        if not set(fields).issubset(row):
            frappe.throw(_("Read access to the item descriptions, groups and stock units is required."),
                         frappe.PermissionError)
        items[row.name] = row
    return items


def _read_boms(field, values, include_cost, default=False):
    filters = [
        ["BOM", "docstatus", "=", 1],
        ["BOM Item", "parentfield", "=", "items"],
    ]
    if default:
        filters += [["BOM", "is_default", "=", 1], ["BOM", "is_active", "=", 1]]
    # Query children through their parent so BOM role, share and user permissions apply.
    header_fields = ["name", "item", "quantity", "company"]
    component_fields = ["idx", "item_code", "bom_no", "do_not_explode", "stock_qty"]
    if include_cost:
        header_fields.append("currency")
        component_fields.extend(["base_amount", "amount"])
    fields = header_fields + [f"items.{key}" for key in component_fields]
    required = set(header_fields + component_fields)
    boms = {}
    for row in _rows("BOM", field, values, fields, filters):
        if not required.issubset(row):
            frappe.throw(
                _("Read access to the BOM component quantities and costs is required."),
                frappe.PermissionError,
            )
        if row.name not in boms:
            boms[row.name] = {"item": row.item, "company": row.company, "currency": row.get("currency"),
                              "quantity": flt(row.quantity), "components": []}
        boms[row.name]["components"].append(
            {
                "idx": row.idx,
                "item_code": row.item_code,
                "stock_qty": flt(row.stock_qty),
                "base_cost": row.get("base_amount"),
                "amount": row.get("amount"),
                "bom_no": None if row.do_not_explode else row.bom_no or None,
                # No linked revision and no explicit stop: the item's default BOM applies, if any.
                "unlinked": not row.do_not_explode and not row.bom_no,
            }
        )
    for bom in boms.values():
        bom["components"].sort(key=lambda row: row["idx"])
    return boms


def _convert_bom_costs(boms, company, currency):
    """Use saved BOM amounts in the budget currency, or the latest recorded buying rate."""
    @lru_cache(maxsize=None)
    def base_currency(owner):
        return frappe.db.get_value("Company", owner, "default_currency")

    @lru_cache(maxsize=None)
    def buying_rate(source):
        if not source or not currency:
            return None
        rate = frappe.db.get_value(
            "Currency Exchange",
            {"from_currency": source, "to_currency": currency, "date": ["<=", nowdate()], "for_buying": 1},
            "exchange_rate", order_by="date desc, modified desc",
        )
        return flt(rate) if flt(rate) > 0 else None

    for bom in boms.values():
        if bom["company"] == company:
            continue
        source = base_currency(bom["company"])
        if source and source == currency:
            continue
        use_bom_currency = currency and bom["currency"] == currency
        rate = None if use_bom_currency else buying_rate(source)
        for line in bom["components"]:
            if use_bom_currency:
                line["base_cost"] = line["amount"]
            elif rate and line["base_cost"] is not None:
                line["base_cost"] = float(line["base_cost"]) * rate
            else:
                line["base_cost"] = None


def _reachable(graph, starts):
    seen, stack = set(), list(starts)
    while stack:
        name = stack.pop()
        if name not in seen:
            seen.add(name)
            stack.extend(graph.get(name, ()))
    return seen


def _drop_looping_defaults(boms, roots):
    """Keep an unlinked component as a raw material when its default BOM leads back to its parent.

    Repacking BOMs do this, such as a product made from a bulk item that is itself made from the product.
    Loops made only of explicitly linked BOMs are data errors and are still rejected by the report.
    """
    graph = {name: set() for name in boms}
    defaulted = defaultdict(list)
    for name, bom in boms.items():
        for line in bom["components"]:
            if line.get("default_bom"):
                defaulted[line["item_code"]].append((name, line))
            elif line["bom_no"]:
                graph[name].add(line["bom_no"])
    for uses in defaulted.values():
        target = uses[0][1]["bom_no"]
        if _reachable(graph, [target]).isdisjoint(name for name, _line in uses):
            for name, _line in uses:
                graph[name].add(target)
        else:
            for _name, line in uses:
                line.update(bom_no=None, default_bom=False, loop=True)
    used = _reachable(graph, roots.values())
    return {name: bom for name, bom in boms.items() if name in used}


def load_bom_data(company, root_items, include_cost=True, currency=None):
    """Follow the exact linked child revision, or the default BOM of a component without a link.

    Defaults of the budget company are preferred over those of other companies.
    """
    frappe.has_permission("Item", "read", throw=True)
    frappe.has_permission("BOM", "read", throw=True)
    items = _items(root_items)
    finished = set(items)
    templates = {row.variant_of for row in items.values() if row.variant_of}
    items.update(_items(templates - finished))
    defaults = {}
    by_item = defaultdict(list)
    searched = set()

    def read_defaults(codes):
        codes = set(codes) - searched
        searched.update(codes)
        for name, bom in _read_boms("item", codes, include_cost, default=True).items():
            if name not in defaults:
                defaults[name] = bom
                by_item[bom["item"]].append(name)

    def default_bom(code):
        candidates = by_item.get(code) or by_item.get(items[code].variant_of, [])
        local = [name for name in candidates if defaults[name]["company"] == company]
        candidates = local or candidates
        if len(candidates) > 1:
            frappe.throw(_("Multiple accessible default BOMs match item {0}: {1}").format(
                escape_html(code), escape_html(", ".join(sorted(candidates)))
            ))
        return candidates[0] if candidates else None

    read_defaults(items)
    roots = {code: name for code in finished if (name := default_bom(code))}

    frontier = {name: defaults[name] for name in sorted(set(roots.values()))}
    boms = {}
    attempted = set(frontier)
    unmatched = {}
    while frontier:
        boms.update(frontier)
        lines = [row for bom in frontier.values() for row in bom["components"]]
        needed_items = {row["item_code"] for row in lines}
        new_items = needed_items.difference(items)
        if new_items:
            visible_items = _items(new_items)
            if new_items.difference(visible_items):
                frappe.throw(
                    _("Read access to all component items in this BOM is required."),
                    frappe.PermissionError,
                )
            items.update(visible_items)
        unlinked = {row["item_code"] for row in lines if row["unlinked"]}
        read_defaults(unlinked | {items[code].variant_of for code in unlinked if items[code].variant_of})
        linked = defaultdict(set)
        for row in lines:
            if row["unlinked"]:
                row["bom_no"] = default_bom(row["item_code"])
                row["default_bom"] = bool(row["bom_no"])
            if row["bom_no"]:
                linked[row["bom_no"]].add(row["item_code"])
        pending = set(linked) - attempted
        attempted.update(pending)
        unmatched.update({name: defaults[name] for name in pending if name in defaults})
        unmatched.update(_read_boms("name", pending.difference(defaults), include_cost))
        frontier = {}
        for name, codes in linked.items():
            candidate = unmatched.get(name)
            if candidate and any(
                candidate["item"] in (code, items[code].variant_of) for code in codes
            ):
                frontier[name] = unmatched.pop(name)
    boms = _drop_looping_defaults(boms, roots)
    if include_cost:
        _convert_bom_costs(boms, company, currency or frappe.db.get_value("Company", company, "default_currency"))
    return items, roots, boms


def _latest_ledger_rates(company, warehouses, codes):
    """Latest positive valuation in the Stock Ledger, restricted to visible entries and warehouses."""
    doctype = "Stock Ledger Entry"
    fields = ["item_code", "valuation_rate", "posting_datetime", "creation", "name"]
    if not codes or not frappe.has_permission(doctype, "read"):
        return {}
    if not set(fields).issubset(get_permitted_fields(doctype, permission_type="read")):
        return {}

    filters = {"company": company, "warehouse": ["in", warehouses], "is_cancelled": 0,
               "docstatus": ["<", 2], "posting_datetime": ["<=", now_datetime()], "valuation_rate": [">", 0]}
    rates = {}
    for start in range(0, len(codes), 500):
        filters["item_code"] = ["in", codes[start:start + 500]]
        visible = frappe.get_list(doctype, filters=filters, fields=fields, order_by="item_code",
                                  limit_page_length=0, run=False)
        # Rank only movements for the unresolved items. Keep the ledger history in the database.
        rows = frappe.db.sql(f"""
            SELECT item_code, valuation_rate FROM (
                SELECT item_code, valuation_rate, ROW_NUMBER() OVER (
                    PARTITION BY item_code ORDER BY posting_datetime DESC, creation DESC, name DESC
                ) AS row_no
                FROM ({visible}) visible_entries
            ) ranked WHERE row_no = 1
        """, as_dict=True)
        rates.update({row.item_code: flt(row.valuation_rate) for row in rows})
    return rates


def load_stock(company, item_codes, include_rate=True):
    """Aggregate current, permission-visible bins in the company's leaf warehouses."""
    if not item_codes:
        return {}
    frappe.has_permission("Warehouse", "read", throw=True)
    frappe.has_permission("Bin", "read", throw=True)
    warehouses = frappe.get_list(
        "Warehouse",
        filters={"company": company, "is_group": 0},
        pluck="name",
        limit_page_length=0,
        order_by=None,
    )
    # The input codes were permission-filtered by load_bom_data.
    stock = {code: {"qty": 0.0, "rate": None} for code in item_codes}
    if not warehouses:
        return stock
    fields = ["item_code", "sum(actual_qty) as qty"]
    required = {"item_code", "qty"}
    if include_rate:
        fields += [
            "sum(stock_value) as stock_value",
            "min(valuation_rate) as min_rate",
            "max(valuation_rate) as max_rate",
        ]
        required.update(("stock_value", "min_rate", "max_rate"))
    filters = [["Bin", "warehouse", "in", warehouses]]
    for row in _rows("Bin", "item_code", stock, fields, filters, group_by="item_code"):
        if not required.issubset(row):
            frappe.throw(_("Read access to the requested stock fields is required."), frappe.PermissionError)
        qty = flt(row.qty)
        rate = None
        if include_rate:
            if qty:
                rate = flt(row.stock_value) / qty
            elif row.min_rate == row.max_rate and flt(row.min_rate) > 0:
                # At zero balance there is a single recorded warehouse rate only when bins agree.
                rate = flt(row.min_rate)
        stock[row.item_code] = {"qty": qty, "rate": rate}
    if include_rate:
        missing = sorted(code for code, balance in stock.items() if balance["rate"] is None)
        for code, rate in _latest_ledger_rates(company, warehouses, missing).items():
            stock[code]["rate"] = rate
    return stock
