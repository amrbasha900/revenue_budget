"""Purely planned discounts, monthly sales and collection timing. No actual ledger writes."""
from collections import defaultdict
from decimal import Decimal

import frappe
from frappe import _
from frappe.utils import flt

from revenue_budget.budget_utils import allocate, currency_precision, money
from revenue_budget.permissions import require_full_scope

MONTHS = ("January", "February", "March", "April", "May", "June",
          "July", "August", "September", "October", "November", "December")
M_INDEX = {m: i for i, m in enumerate(MONTHS)}
MAX_LAG = 12

def _money(value, precision=2):
    return money(value, precision)


def _precision(company):
    """Decimal places of the company currency; two when the company is not on this site."""
    currency = frappe.db.get_value("Company", company, "default_currency") if company else None
    return currency_precision(currency) if currency else 2


def _year(fiscal_year):
    """Calendar year of the plan. Settlement months are counted from January, so the fiscal
    year must run from 1 January to 31 December; its name can be anything."""
    text = str(fiscal_year)
    dates = frappe.db.get_value("Fiscal Year", text, ["year_start_date", "year_end_date"])
    if not dates:
        if text.isdigit() and len(text) == 4:
            return int(text)
        frappe.throw(_("Fiscal Year {0} was not found.").format(text))
    start, end = dates
    if (start.month, start.day, end.month, end.day) != (1, 1, 12, 31) or start.year != end.year:
        frappe.throw(_(
            "Commercial plans support fiscal years that run from 1 January to 31 December. "
            "Fiscal Year {0} runs from {1} to {2}."
        ).format(text, start, end))
    return start.year


def _fiscal_year_name(year):
    """Name of the calendar fiscal year for a year number, whatever it is called."""
    name = frappe.db.get_value("Fiscal Year", {
        "year_start_date": f"{int(year)}-01-01", "year_end_date": f"{int(year)}-12-31",
    }, "name")
    return name or str(year)

def validate_plan(plan):
    year = _year(plan.fiscal_year)
    if not plan.company or not plan.customer:
        frappe.throw(_("Company and customer are required."))
    if not 0 <= int(plan.debt_age_months or 0) <= MAX_LAG:
        frappe.throw(_("Collection lag must be between 0 and 12 months."))
    base = frappe.db.get_value("Company", plan.company, "default_currency")
    if not base:
        frappe.throw(_("Company base currency is required."))
    if plan.currency and plan.currency != base:
        frappe.throw(_("Plan currency must equal the company base currency."))
    plan.currency = base
    codes = set()
    tiers = defaultdict(list)
    for tier in plan.tier_rules:
        tiers[tier.rule_code].append(tier)
        if flt(tier.min_sales) < 0 or flt(tier.max_sales) < 0:
            frappe.throw(_("Tier limits cannot be negative."))
        if flt(tier.max_sales) and flt(tier.max_sales) <= flt(tier.min_sales):
            frappe.throw(_("Tier upper bound must exceed lower bound."))
        if not 0 <= flt(tier.discount_percentage) <= 100 or flt(tier.fixed_bonus) < 0:
            frappe.throw(_("Invalid tier discount or fixed bonus."))
    for rule in plan.discount_rules:
        if rule.rule_code in codes or not rule.rule_code or not rule.rule_title:
            frappe.throw(_("Discount rule codes must be unique and named."))
        codes.add(rule.rule_code)
        kind = rule.calculation_type
        if kind not in ("Percentage", "Fixed Amount", "Tiered"):
            frappe.throw(_("Invalid calculation type."))
        if rule.from_month not in M_INDEX or rule.to_month not in M_INDEX or M_INDEX[rule.from_month] > M_INDEX[rule.to_month]:
            frappe.throw(_("Start month must not exceed end month."))
        if rule.scope_type not in ("All Items", "Item Group", "Item"):
            frappe.throw(_("Unsupported item scope."))
        if rule.scope_type == "Item" and not rule.item_code:
            frappe.throw(_("Choose an item for Item scope."))
        if rule.scope_type == "Item Group" and not rule.item_group:
            frappe.throw(_("Choose an item group for Item Group scope."))
        if rule.scope_type != "Item" and rule.item_code:
            frappe.throw(_("Item is only allowed for Item scope."))
        if rule.scope_type != "Item Group" and rule.item_group:
            frappe.throw(_("Item Group is only allowed for Item Group scope."))
        if rule.base_type not in ("Before Item Discount", "After Item Discount"):
            frappe.throw(_("Choose a valid calculation base."))
        if rule.settlement_type not in ("With Sales Collection", "Specific Month"):
            frappe.throw(_("Choose a settlement timing."))
        if rule.settlement_type == "Specific Month":
            if rule.settlement_month not in M_INDEX or int(rule.settlement_year or 0) < year:
                frappe.throw(_("Specific settlement requires a valid month and a year not before the plan year."))
            if int(rule.settlement_year) > year + 1:
                frappe.throw(_("Settlement may extend at most to the following year."))
        elif rule.settlement_month or int(rule.settlement_year or 0):
            frappe.throw(_("Specific month/year are only allowed for Specific Month settlement."))
        if kind == "Percentage":
            if not 0 <= flt(rule.percentage) <= 100 or flt(rule.fixed_amount) or rule.fixed_frequency or rule.target_period or rule.tier_method:
                frappe.throw(_("Percentage rule permits only the percentage calculation fields."))
        elif kind == "Fixed Amount":
            if flt(rule.fixed_amount) < 0 or rule.fixed_frequency not in ("Monthly", "Once"):
                frappe.throw(_("Fixed amount must be nonnegative with Monthly or Once frequency."))
            if flt(rule.percentage) or rule.target_period or rule.tier_method:
                frappe.throw(_("Fixed rule cannot contain percent or tier options."))
        else:
            if rule.target_period not in ("Monthly", "Quarterly", "Annual") or rule.tier_method not in ("Whole Band", "Progressive"):
                frappe.throw(_("Tiered rules require target period and calculation method."))
            if flt(rule.percentage) or flt(rule.fixed_amount) or rule.fixed_frequency:
                frappe.throw(_("Tiered rule cannot contain basic percentage or fixed amount."))
        if kind != "Tiered" and rule.rule_code in tiers:
            frappe.throw(_("Tier lines are only allowed for Tiered rules."))
        if kind == "Tiered":
            bands = sorted(tiers[rule.rule_code], key=lambda t: flt(t.min_sales))
            if not bands or flt(bands[0].min_sales) != 0:
                frappe.throw(_("Tiers must start at zero for {0}.").format(rule.rule_code))
            previous_upper = 0
            for index, band in enumerate(bands):
                if flt(band.min_sales) != previous_upper:
                    frappe.throw(_("Tier boundaries must be continuous without overlaps or gaps."))
                if not flt(band.max_sales) and index != len(bands) - 1:
                    frappe.throw(_("Unlimited upper tier must be last."))
                previous_upper = flt(band.max_sales)
            if previous_upper:
                frappe.throw(_("Last tier must have no upper limit."))
    for code in tiers:
        if code not in codes:
            frappe.throw(_("Tier references an unknown rule: {0}").format(code))


def _eligible(item, rule):
    if rule.scope_type == "Item":
        return item.item_code == rule.item_code
    if rule.scope_type == "Item Group":
        return item.item_group == rule.item_group
    return True


def _tier_award(amount, bands, method):
    ordered = sorted(bands, key=lambda r: flt(r.min_sales))
    chosen = None
    result = 0.0
    for row in ordered:
        lower, upper = flt(row.min_sales), flt(row.max_sales)
        if amount >= lower and (not upper or amount < upper):
            chosen = row
        if method == "Progressive":
            portion = max(0.0, min(amount, upper) - lower) if upper else max(0.0, amount - lower)
            result += portion * flt(row.discount_percentage) / 100.0
    if not chosen:
        return 0.0
    if method == "Whole Band":
        result = amount * flt(chosen.discount_percentage) / 100.0
    return result + flt(chosen.fixed_bonus)


def _periods(rule):
    eligible = list(range(M_INDEX[rule.from_month], M_INDEX[rule.to_month] + 1))
    if rule.calculation_type != "Tiered" or rule.target_period == "Monthly":
        return [[m] for m in eligible]
    if rule.target_period == "Quarterly":
        return [[m for m in eligible if m // 3 == q] for q in range(4) if any(m // 3 == q for m in eligible)]
    return [eligible]


def _spread(amount, months, weights, precision=2):
    """Cents-safe weighted distribution, preserving exact planned award."""
    total = sum(weights.get(m, 0.0) for m in months)
    if total <= 0:
        return [(months[-1], _money(amount, precision))] if months else []
    remaining = _money(amount, precision)
    result = []
    for m in months[:-1]:
        part = _money(amount * weights.get(m, 0.0) / total, precision)
        result.append((m, part))
        remaining = _money(remaining - part, precision)
    result.append((months[-1], remaining))
    return result


def sales_for_year(company, customer, year):
    scope = {
        "company": company, "customer": customer, "fiscal_year": _fiscal_year_name(year),
        "docstatus": 1, "budget_status": "Active",
    }
    # Tiers and discounts depend on the customer's whole year: a partial view would silently
    # change the award, so the calculation stops unless every budget of the year is readable.
    require_full_scope("Customer Revenue Budget", scope, _("budget of this customer"))
    records = frappe.get_all("Customer Revenue Budget", filters=scope,
                             fields=["name", "budget_month", "exchange_rate"])
    monthly = defaultdict(lambda: {"gross": 0.0, "after_item_discount": 0.0, "items": []})
    for record in records:
        budget = frappe.get_doc("Customer Revenue Budget", record.name)
        month = M_INDEX.get(record.budget_month)
        if month is None:
            continue
        for row in budget.items:
            gross = flt(row.planned_gross_revenue) * flt(record.exchange_rate)
            net = flt(row.planned_net_revenue_base)
            entry = frappe._dict({"item_code": row.item_code, "item_group": row.item_group,
                                  "gross": gross, "net": net, "budget": budget.name,
                                  "sales_row_id": row.sales_row_id, "row": row.name})
            monthly[month]["items"].append(entry)
            monthly[month]["gross"] += gross
            monthly[month]["after_item_discount"] += net
    return monthly, len(records)


def calculate_year(plan, sales=None):
    """Discounts and collection timing of one plan year. `sales` is (monthly, count) when the
    caller already holds the year's approved sales; otherwise they are read with permissions."""
    year = _year(plan.fiscal_year)
    precision = _precision(plan.company)
    rule_amounts = {}
    sales, count = sales or sales_for_year(plan.company, plan.customer, year)
    lag = int(plan.debt_age_months)
    allocations = defaultdict(float)
    ledgers = []
    settled = defaultdict(float)
    discounts_by_sale_month = defaultdict(float)
    sales_discount_details = defaultdict(list)
    tiers = defaultdict(list)
    for t in plan.tier_rules:
        tiers[t.rule_code].append(t)

    for rule in plan.discount_rules:
        amount_by_month = defaultdict(float)
        start, end = M_INDEX[rule.from_month], M_INDEX[rule.to_month]
        weights = {}
        calculation_details = {}
        for m in range(start, end + 1):
            field = "gross" if rule.base_type == "Before Item Discount" else "net"
            weights[m] = sum(flt(item[field]) for item in sales[m]["items"] if _eligible(item, rule))
        if rule.calculation_type == "Fixed Amount":
            months = list(range(start, end + 1))
            fixed_amount = flt(rule.fixed_amount)
            if rule.fixed_frequency == "Once":
                amount_by_month.update(_spread(fixed_amount, months, dict.fromkeys(months, 1.0), precision))
            else:
                amount_by_month.update(dict.fromkeys(months, fixed_amount))
        elif rule.calculation_type == "Percentage":
            for m in range(start, end + 1):
                amount_by_month[m] += weights[m] * flt(rule.percentage) / 100
        else:
            for months in _periods(rule):
                basis = sum(weights[m] for m in months)
                bands = tiers[rule.rule_code]
                award = _tier_award(basis, bands, rule.tier_method)
                chosen = next((band for band in bands if basis >= flt(band.min_sales)
                               and (not flt(band.max_sales) or basis < flt(band.max_sales))), None)
                for m, portion in _spread(award, months, weights, precision):
                    amount_by_month[m] += portion
                    calculation_details[m] = {
                        "period_basis": _money(basis, precision), "period_award": _money(award, precision),
                        "period": rule.target_period, "tier_method": rule.tier_method,
                        "tier_percentage": flt(chosen.discount_percentage) if chosen else None,
                        "tier_minimum": flt(chosen.min_sales) if chosen else None,
                        "tier_bonus": flt(chosen.fixed_bonus) if chosen else 0,
                        "period_start": MONTHS[months[0]], "period_end": MONTHS[months[-1]],
                    }

        rule_amounts[rule.rule_code] = {
            "rule": rule, "months": {m: _money(val, precision) for m, val in amount_by_month.items()},
        }
        for m, val in amount_by_month.items():
            if rule.settlement_type == "With Sales Collection":
                year_offset, settlement_month = divmod(m + lag, 12)
                settlement_year = year + year_offset
            else:
                settlement_month = M_INDEX[rule.settlement_month]
                settlement_year = int(rule.settlement_year)
            sales_discount_details[m].append({
                "rule": rule.rule_code, "title": rule.rule_title,
                "type": rule.calculation_type, "basis": _money(weights[m], precision),
                "base_type": rule.base_type,
                "scope": rule.item_code or rule.item_group or rule.scope_type,
                "percentage": flt(rule.percentage),
                "fixed_amount": flt(rule.fixed_amount), "fixed_frequency": rule.fixed_frequency,
                "month_count": end - start + 1, "discount": _money(val, precision),
                "settlement_month": MONTHS[settlement_month], "settlement_year": settlement_year,
                **calculation_details.get(m, {}),
            })

        if rule.settlement_type == "With Sales Collection":
            for m, val in amount_by_month.items():
                settlement_year, month = divmod(m + lag, 12)
                target_year = year + settlement_year
                key = (target_year, month)
                val = _money(val, precision)
                allocations[key] += val
                discounts_by_sale_month[m] += val
                ledgers.append({"rule": rule.rule_code, "sales_month": MONTHS[m],
                                "settlement_year": target_year, "settlement_month": MONTHS[month],
                                "discount": val, "mode": "With Sales Collection"})
        else:
            target_year = int(rule.settlement_year)
            target_month = M_INDEX[rule.settlement_month]
            # Aggregate periodic award, settle once only in selected month.
            total = _money(sum(amount_by_month.values()), precision)
            allocations[(target_year, target_month)] += total
            for m, val in amount_by_month.items():
                discounts_by_sale_month[m] += _money(val, precision)
            ledgers.append({"rule": rule.rule_code, "sales_month": _("Applicable Period"),
                            "settlement_year": target_year, "settlement_month": rule.settlement_month,
                            "discount": total, "mode": "Specific Month"})

    sales_schedule = defaultdict(float)
    for m in range(12):
        target_year, target_month = year + (m + lag) // 12, (m + lag) % 12
        sales_schedule[(target_year, target_month)] += sales[m]["after_item_discount"]
    return {
        "year": year, "lag": lag, "count": count, "sales": sales,
        "expected_collections": sales_schedule, "collection_discounts": allocations,
        "discounts_by_sale_month": discounts_by_sale_month, "discount_details": ledgers,
        "sales_discount_details": sales_discount_details,
        "rule_amounts": rule_amounts, "precision": precision,
    }


def active_plan(company, customer, year):
    names = frappe.get_all("Revenue Commercial Plan", filters={
        "company": company, "customer": customer, "fiscal_year": _fiscal_year_name(year),
        "docstatus": 1, "plan_status": "Active",
    }, pluck="name")
    if len(names) > 1:
        frappe.throw(_("More than one active commercial plan exists for this period."))
    if not names:
        return None
    plan = frappe.get_doc("Revenue Commercial Plan", names[0])
    plan.check_permission("read")
    return plan


def forecast(company, customer, year, draft_plan=None):
    year = int(year)
    selected = draft_plan or active_plan(company, customer, year)
    if not selected:
        frappe.throw(_("No commercial plan exists for the chosen customer and year."))
    current = calculate_year(selected)
    precision = current.get("precision", 2)
    previous_plan = active_plan(company, customer, year - 1)
    previous = calculate_year(previous_plan) if previous_plan else None
    warnings = []
    if not current["count"]:
        warnings.append(_("No active submitted monthly revenue budgets were found for this year."))
    if current["lag"] and not previous_plan:
        warnings.append(_("Previous-year commercial plan is missing; opening collections are not estimated."))
    output = []
    for m in range(12):
        k = (year, m)
        now = current["sales"][m]
        new_collections = flt(current["expected_collections"].get(k))
        old_collections = flt(previous["expected_collections"].get(k)) if previous else 0.0
        current_disc = flt(current["collection_discounts"].get(k))
        prev_disc = flt(previous["collection_discounts"].get(k)) if previous else 0.0
        planned_discount = flt(current["discounts_by_sale_month"].get(m))
        output.append({
            "month": MONTHS[m], "gross_sales": _money(now["gross"], precision),
            "sales_after_item_discount": _money(now["after_item_discount"], precision),
            "commercial_discount_on_sales": _money(planned_discount, precision),
            "sales_discount_details": current["sales_discount_details"].get(m, []),
            "planned_net_revenue": _money(now["after_item_discount"] - planned_discount, precision),
            "collections_prior_year": _money(old_collections, precision),
            "collections_current_year": _money(new_collections, precision),
            "expected_collection_before_discount": _money(new_collections + old_collections, precision),
            "discount_on_collection": _money(current_disc + prev_disc, precision),
            "expected_net_collection": _money(new_collections + old_collections - current_disc - prev_disc, precision),
        })
    return {
        "company": company, "customer": customer, "year": year,
        "lag_months": current["lag"], "currency": selected.currency,
        "rows": output, "warnings": warnings,
        "rule_details": [
            row for row in (previous["discount_details"] if previous else []) + current["discount_details"]
            if row["settlement_year"] == year
        ],
    }


@frappe.whitelist()
def preview(plan_name):
    if not frappe.has_permission("Revenue Commercial Plan", "read", plan_name):
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    doc = frappe.get_doc("Revenue Commercial Plan", plan_name)
    if not frappe.has_permission("Customer Revenue Budget", "report"):
        frappe.throw(_("Not permitted to report budgets"), frappe.PermissionError)
    validate_plan(doc)
    return forecast(doc.company, doc.customer, _year(doc.fiscal_year), draft_plan=doc)


@frappe.whitelist()
def preview_draft(doc):
    doc = frappe.parse_json(doc) if isinstance(doc, str) else doc
    plan = frappe.get_doc(doc)
    if not frappe.has_permission("Revenue Commercial Plan", "create"):
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    if not frappe.has_permission("Company", "read", plan.company):
        frappe.throw(_("Not permitted for company"), frappe.PermissionError)
    if not frappe.has_permission("Customer Revenue Budget", "report"):
        frappe.throw(_("Not permitted to report budgets"), frappe.PermissionError)
    validate_plan(plan)
    return forecast(plan.company, plan.customer, _year(plan.fiscal_year), draft_plan=plan)


def line_discounts(result):
    """Share each rule's monthly discount among the lines it applies to.

    Returns ({line row name: amount in company currency}, unallocated amount). Lines are weighted
    by the rule's own basis; leftover cents go to the largest remainder, then by sales row id, so
    the same plan always gives the same split. A fixed amount in a month with no eligible sales
    has no line to carry it and is reported as unallocated.
    """
    precision = result.get("precision", 2)
    by_line = defaultdict(float)
    unallocated = 0.0
    for entry in result.get("rule_amounts", {}).values():
        rule = entry["rule"]
        field = "gross" if rule.base_type == "Before Item Discount" else "net"
        for month, amount in entry["months"].items():
            lines = [item for item in result["sales"][month]["items"] if _eligible(item, rule)]
            weights = [(item.sales_row_id or item.row, flt(item[field])) for item in lines]
            shares = allocate(amount, weights, precision)
            if not sum(shares.values()):
                unallocated += flt(amount)
                continue
            keys = {item.sales_row_id or item.row: item.row for item in lines}
            for key, share in shares.items():
                by_line[keys[key]] += share
    return {row: _money(value, precision) for row, value in by_line.items()}, _money(unallocated, precision)


def sync_line_discounts(company, customer, fiscal_year):
    """Write the agreement discount of the active commercial plan onto the customer's approved lines.

    A tier depends on the whole year, so every approved month of the year is recalculated. Only the
    derived agreement-discount and final-net figures change; entered values are never touched.
    """
    names = frappe.get_all("Revenue Commercial Plan", filters={
        "company": company, "customer": customer, "fiscal_year": fiscal_year,
        "docstatus": 1, "plan_status": "Active",
    }, pluck="name")
    shares, unallocated = {}, 0.0
    budgets = frappe.get_all("Customer Revenue Budget", filters={
        "company": company, "customer": customer, "fiscal_year": fiscal_year,
        "docstatus": 1, "budget_status": "Active",
    }, pluck="name")
    if len(names) == 1 and budgets:
        plan = frappe.get_doc("Revenue Commercial Plan", names[0])
        # A system recalculation: it must see the whole year whoever triggered it.
        shares, unallocated = line_discounts(calculate_year(plan, sales=_sales_of(budgets)))
    base_precision = _precision(company)
    for name in budgets:
        budget = frappe.get_doc("Customer Revenue Budget", name)
        precision = currency_precision(budget.currency)
        rate = flt(budget.exchange_rate) or 1
        totals = {"commercial": 0.0, "final": 0.0, "final_base": 0.0}
        for row in budget.items:
            discount = _money(flt(shares.get(row.name)) / rate, precision)
            final = _money(flt(row.planned_net_revenue) - flt(row.planned_return_amount) - discount, precision)
            final_base = _money(final * rate, base_precision)
            if (discount, final, final_base) != (
                flt(row.commercial_discount_amount), flt(row.planned_final_net_revenue),
                flt(row.planned_final_net_revenue_base),
            ):
                frappe.db.set_value("Revenue Budget Item", row.name, {
                    "commercial_discount_amount": discount, "planned_final_net_revenue": final,
                    "planned_final_net_revenue_base": final_base,
                }, update_modified=False)
            totals["commercial"] += discount
            totals["final"] += final
            totals["final_base"] += final_base
        frappe.db.set_value("Customer Revenue Budget", name, {
            "total_commercial_discount": _money(totals["commercial"], precision),
            "total_final_net_revenue": _money(totals["final"], precision),
            "total_final_net_revenue_base": _money(totals["final_base"], base_precision),
        }, update_modified=False)
    return {"budgets": len(budgets), "lines": len(shares), "unallocated": unallocated}


def _sales_of(budgets):
    monthly = defaultdict(lambda: {"gross": 0.0, "after_item_discount": 0.0, "items": []})
    for name in budgets:
        budget = frappe.get_doc("Customer Revenue Budget", name)
        month = M_INDEX.get(budget.budget_month)
        if month is None:
            continue
        for row in budget.items:
            gross = flt(row.planned_gross_revenue) * flt(budget.exchange_rate)
            net = flt(row.planned_net_revenue_base)
            monthly[month]["items"].append(frappe._dict({
                "item_code": row.item_code, "item_group": row.item_group, "gross": gross, "net": net,
                "budget": budget.name, "sales_row_id": row.sales_row_id, "row": row.name,
            }))
            monthly[month]["gross"] += gross
            monthly[month]["after_item_discount"] += net
    return monthly, len(budgets)
