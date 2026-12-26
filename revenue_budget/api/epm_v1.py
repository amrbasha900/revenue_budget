"""Shared read contract `epm.v1`: the approved plan of whole months, as data only.

Financial Budget reads this to map and release the plan. Nothing here writes a document, a general
ledger entry or a stock ledger entry.

Layers
  POSTING      a planned financial amount, awaiting the finance mapping.
  ATTRIBUTION  a final assignment of a posting to an item, customer or sales line.
  COMPONENT    a breakdown of an amount that already exists (what the cost of goods sold is made of).
  DRIVER       a quantity or a basis. Never added to money.

`signed_base_amount` is the effect on profit in company currency: revenue is positive, discounts,
returns and expenses are negative, and the absorption that offsets factory expense is positive.
"""

import hashlib
import json

import frappe
from frappe import _
from frappe.utils import add_days, flt, get_first_day, get_last_day, getdate

from revenue_budget import costing
from revenue_budget.budget_utils import MONTHS, allocate, currency_precision, money
from revenue_budget.permissions import BUDGET, PLAN
from revenue_budget.plan_data import approved_sales, sales_fingerprint

SCHEMA = "epm.v1"
COSTING_POLICY = "RB.COST.MOVING_AVERAGE.MONTH.1"
COST_PLAN = "Item Cost Plan"
ROW_FIELDS = (
	"source_key", "parent_key", "root_key", "layer", "event", "source_doctype", "source_name", "source_row_id",
	"revision", "period_start", "account", "original_cost_center", "receiving_cost_center", "product_cost_center",
	"sales_channel", "item_code", "item_group", "brand", "customer", "customer_group", "territory", "sales_person",
	"sales_row_id", "qty", "uom", "source_currency", "source_amount", "exchange_rate", "signed_base_amount",
	"statement_line", "allocation_ref", "coverage", "reason",
)
FINGERPRINT_FIELDS = (
	"source_key", "parent_key", "layer", "event", "account", "original_cost_center", "receiving_cost_center",
	"product_cost_center", "sales_channel", "item_code", "customer", "sales_row_id", "qty", "source_amount",
	"signed_base_amount", "statement_line", "allocation_ref", "coverage",
)
NOT_APPLICABLE = {
	"view": "A plan read has one view; ORIGINAL and AFTER are built by the consumer from the layers.",
	"finance_book": "The plan is not specific to a finance book.",
	"include_default_book_entries": "The plan is not specific to a finance book.",
	"release_id": "Releases are owned by Financial Budget.",
	"mapping_revision": "The finance mapping is owned by Financial Budget.",
}


def read_approved_plan(company, period_start, period_end, *, manifest=None):
	"""Approved sales and costs of whole months for one company.

	With `manifest`, the exact documents named in it must still be the approved ones; otherwise
	the read reports the difference and returns no rows, and never falls back to the latest.
	"""
	frappe.has_permission("Company", "read", company, throw=True)
	frappe.has_permission(BUDGET, "read", throw=True)
	months = _months(company, period_start, period_end)
	currency = frappe.get_cached_value("Company", company, "default_currency")
	precision = currency_precision(currency)
	rows, issues, resolved = [], [], []
	for month in months:
		reference = _read_month(company, month, precision, rows, issues)
		resolved.append(reference)
	fingerprint = _fingerprint(rows)
	result = {
		"schema_version": SCHEMA, "company": company, "period_start": str(getdate(period_start)),
		"period_end": str(getdate(period_end)), "fiscal_year": sorted({month.fiscal_year for month in months}),
		"currency": currency, "precision": precision, "view": None, "finance_book": None,
		"include_default_book_entries": None, "release_id": None,
		"manifest": {"schema_version": SCHEMA, "months": resolved, "fingerprint": fingerprint},
		"policy_id": COSTING_POLICY, "mapping_revision": None, "fingerprint": fingerprint,
		"not_applicable": NOT_APPLICABLE, "status": None, "rows": rows, "issues": issues,
	}
	differences = _manifest_differences(manifest, result["manifest"]) if manifest else []
	if differences:
		result.update(status="MANIFEST_MISMATCH", rows=[], issues=differences)
	elif not rows:
		result["status"] = "EMPTY"
	else:
		result["status"] = "PARTIAL" if any(issue["severity"] == "ERROR" for issue in issues) else "COMPLETE"
	return result


# ---- period
def _months(company, period_start, period_end):
	from erpnext.accounts.utils import get_fiscal_year

	start, end = getdate(period_start), getdate(period_end)
	if start != get_first_day(start) or end != get_last_day(end) or end < start:
		frappe.throw(_("Read whole months: from the first day of a month to the last day of a month."))
	months, day = [], start
	while day <= end:
		fiscal_year = get_fiscal_year(day, company=company)[0]
		months.append(frappe._dict(fiscal_year=fiscal_year, budget_month=MONTHS[day.month - 1], start=day, period=day.strftime("%Y-%m")))
		day = add_days(get_last_day(day), 1)
	return months


# ---- one month
def _read_month(company, month, precision, rows, issues):
	def issue(code, severity, message, ref=None):
		issues.append({"code": code, "severity": severity, "period_start": str(month.start), "message": message, "ref": ref})

	def key(code, name, row, event):
		return "|".join(["RB", company, code, str(name), str(row or ""), event, month.period])

	def add(**values):
		row = dict.fromkeys(ROW_FIELDS)
		row.update(period_start=str(month.start), source_currency=values.pop("source_currency", None), **values)
		row["root_key"] = row["root_key"] or row["parent_key"] or row["source_key"]
		rows.append(row)
		return row["source_key"]

	sales = approved_sales(company, month.fiscal_year, month.budget_month)
	reference = {"period_start": str(month.start), "sales": [], "commercial": [], "cost": None}
	if not sales:
		issue("NO_APPROVED_SALES", "ERROR", _("No approved customer budget for this month."))
	drafts = frappe.db.count(BUDGET, {"company": company, "fiscal_year": month.fiscal_year, "budget_month": month.budget_month, "docstatus": 0})
	if drafts:
		issue("DRAFT_BUDGETS_PENDING", "WARNING", _("{0} draft customer budgets of this month are not approved and are not in this read.").format(drafts))

	seen = {}
	for line in sales:
		seen[line.budget] = {"doctype": BUDGET, "name": line.budget, "revision": line.revision_no, "series": line.series}
		dims = dict(
			source_doctype=BUDGET, source_name=line.budget, source_row_id=line.name, revision=line.revision_no,
			product_cost_center=line.product_cost_center, sales_channel=line.sales_channel, item_code=line.item_code,
			item_group=line.item_group, brand=line.brand, customer=line.customer, customer_group=line.customer_group,
			territory=line.territory, sales_row_id=line.sales_row_id, exchange_rate=line.exchange_rate,
			source_currency=line.currency,
		)
		line.dims = dims
		if not line.product_cost_center:
			issue("MISSING_PRODUCT_COST_CENTER", "ERROR", _("Sales line {0} of item {1} has no product cost center.").format(line.sales_row_id, line.item_code), line.sales_row_id)
		if not line.income_account:
			issue("MISSING_INCOME_ACCOUNT", "WARNING", _("Sales line {0} of item {1} has no income account; finance resolves it in the mapping.").format(line.sales_row_id, line.item_code), line.sales_row_id)
		root = key("CRB", line.budget, line.sales_row_id, "SALES_GROSS")
		coverage = "COMPLETE" if line.income_account else "ACCOUNT_PENDING"
		for event, statement_line, source_amount, base in (
			("SALES_GROSS", "GROSS", flt(line.planned_gross_revenue), line.gross_base),
			("LINE_DISCOUNT", "DISCOUNT", -flt(line.planned_discount_amount), -line.discount_base),
			("SALES_RETURN", "RETURNS", -flt(line.planned_return_amount), -line.return_base),
			("COMMERCIAL_DISCOUNT", "COMMERCIAL_DISCOUNT", -flt(line.commercial_discount_amount), -line.commercial_base),
		):
			if event != "SALES_GROSS" and not base:
				continue
			add(
				source_key=key("CRB", line.budget, line.sales_row_id, event), root_key=root, layer="POSTING", event=event,
				account=line.income_account if event == "SALES_GROSS" else None, original_cost_center=line.product_cost_center,
				source_amount=source_amount, signed_base_amount=base, statement_line=statement_line,
				coverage=coverage if event == "SALES_GROSS" else "ACCOUNT_PENDING", **dims,
			)
		add(
			source_key=key("CRB", line.budget, line.sales_row_id, "SALES_QTY"), root_key=root, layer="DRIVER", event="SALES_QTY",
			qty=line.net_qty, uom=line.uom, statement_line="QTY", coverage="COMPLETE", **dims,
		)
	reference["sales"] = sorted(seen.values(), key=lambda entry: entry["name"])
	reference["commercial"] = [
		{"doctype": PLAN, "name": plan.name, "revision": plan.revision_no}
		for plan in frappe.get_all(
			PLAN, filters={"company": company, "fiscal_year": month.fiscal_year, "docstatus": 1, "plan_status": "Active",
				"customer": ["in", sorted({line.customer for line in sales}) or [""]]},
			fields=["name", "revision_no"], order_by="name asc",
		)
	]

	plan_name = frappe.db.get_value(COST_PLAN, {"company": company, "fiscal_year": month.fiscal_year, "budget_month": month.budget_month, "docstatus": 1, "plan_status": "Active"})
	if not plan_name:
		if sales:
			issue("NO_COST_PLAN", "ERROR", _("No approved cost plan for this month: the read holds sales only."))
		return reference
	plan = frappe.get_doc(COST_PLAN, plan_name)
	plan.check_permission("read")
	reference["cost"] = {"doctype": COST_PLAN, "name": plan.name, "revision": plan.revision_no, "fingerprint": plan.fingerprint}
	if plan.sales_fingerprint != sales_fingerprint(sales):
		issue("COST_PLAN_STALE", "ERROR", _("Approved sales changed after cost plan {0} was approved. Revise the cost plan.").format(plan.name), plan.name)
	_cost_rows(plan, sales, precision, add, key, issue)
	return reference


def _cost_rows(plan, sales, precision, add, key, issue):
	by_item, by_row_id = {}, {}
	for line in sales:
		by_item.setdefault(line.item_code, []).append(line)
		by_row_id[line.sales_row_id] = line
	base = dict(source_doctype=COST_PLAN, source_name=plan.name, revision=plan.revision_no)

	totals = {}
	for total in plan.totals:
		absorbed = money(flt(total.monthly_amount) - flt(total.retained_amount), precision)
		conversion = total.treatment == "ELIGIBLE_CONVERSION"
		event = "FACTORY_EXPENSE" if conversion else "SELLING_EXPENSE"
		posting = add(
			source_key=key("ICP", plan.name, total.line_id, event), layer="POSTING", event=event, source_row_id=total.name,
			account=total.account, original_cost_center=total.financial_cost_center or total.original_cost_center,
			source_amount=-flt(total.monthly_amount), signed_base_amount=-flt(total.monthly_amount),
			statement_line=f"{total.cost_type}_EXPENSE" if conversion else total.cost_type,
			allocation_ref=total.source_ref, coverage="COMPLETE", **base,
		)
		totals[total.line_id] = (total, posting)
		if conversion and absorbed:
			# The cost that entered stock offsets the factory expense once, at the same cost center.
			add(
				source_key=key("ICP", plan.name, total.line_id, "ABSORPTION"), root_key=posting, layer="POSTING", event="ABSORPTION",
				source_row_id=total.name, original_cost_center=total.financial_cost_center or total.original_cost_center,
				source_amount=absorbed, signed_base_amount=absorbed, statement_line=f"{total.cost_type}_ABSORBED",
				allocation_ref=total.source_ref, coverage="ACCOUNT_PENDING", **base,
			)
		if flt(total.retained_amount):
			add(
				source_key=key("ICP", plan.name, total.line_id, "RETAINED"), parent_key=posting, layer="ATTRIBUTION", event="RETAINED",
				source_row_id=total.name, receiving_cost_center=total.financial_cost_center or total.original_cost_center,
				source_amount=-flt(total.retained_amount), signed_base_amount=-flt(total.retained_amount),
				statement_line=total.cost_type if not conversion else f"{total.cost_type}_EXPENSE",
				coverage="RETAINED", reason=f"{total.retained_reason} -> {total.retained_destination}", **base,
			)

	for share in plan.shares:
		total, posting = totals[share.source_line_id]
		if total.treatment == "ELIGIBLE_CONVERSION":
			add(
				source_key=key("ICP", plan.name, share.share_id, "CONVERSION_SHARE"), parent_key=posting, layer="DRIVER",
				event="CONVERSION_SHARE", source_row_id=share.name, receiving_cost_center=share.receiving_cost_center,
				item_code=share.item_code, qty=flt(share.quantity) or None, uom=share.stock_uom, source_amount=flt(share.amount),
				statement_line=total.cost_type, allocation_ref=share.share_id, coverage="COMPLETE",
				reason=share.quantity_basis, **base,
			)
			continue
		if share.sales_row_id:
			targets = [(by_row_id.get(share.sales_row_id), flt(share.amount))]
		else:
			eligible = [
				line for line in by_item.get(share.item_code, [])
				if (not share.customer or line.customer == share.customer) and (not share.sales_channel or line.sales_channel == share.sales_channel)
			]
			split = allocate(share.amount, [(line.sales_row_id, max(flt(line.net_base), 0)) for line in eligible], precision)
			targets = [(line, split[line.sales_row_id]) for line in eligible if split.get(line.sales_row_id)]
		if not targets or not targets[0][0]:
			issue("UNALLOCATED_SELLING_SHARE", "ERROR", _("Selling share {0} has no approved sales line to carry it.").format(share.share_id), share.share_id)
			targets = [(None, flt(share.amount))]
		for line, amount in targets:
			dims = {field: value for field, value in (line.dims if line else {}).items() if field not in ("source_doctype", "source_name", "source_row_id", "revision", "exchange_rate", "source_currency")}
			dims.setdefault("item_code", share.item_code)
			add(
				source_key=key("ICP", plan.name, f"{share.share_id}:{line.sales_row_id if line else 'UNALLOCATED'}", "SELLING_SHARE"),
				parent_key=posting, layer="ATTRIBUTION", event="SELLING_SHARE", source_row_id=share.name,
				receiving_cost_center=share.receiving_cost_center or (line.product_cost_center if line else None),
				source_amount=-amount, signed_base_amount=-amount, statement_line=total.cost_type, allocation_ref=share.share_id,
				coverage="COMPLETE" if line else "UNALLOCATED", reason=share.quantity_basis, **base, **dims,
			)

	costed = set()
	for item in plan.items:
		costed.add(item.item_code)
		components = json.loads(item.components or "{}")
		item_base = dict(base, source_row_id=item.name, item_code=item.item_code, uom=item.stock_uom)
		for event, qty, value in (
			("OPENING_STOCK", item.opening_qty, item.opening_value), ("PRODUCTION", item.production_qty, item.production_value),
			("CLOSING_STOCK", item.closing_qty, item.closing_value),
		):
			add(
				source_key=key("ICP", plan.name, item.item_code, event), layer="DRIVER", event=event, qty=flt(qty),
				source_amount=flt(value), statement_line=event, coverage="COMPLETE", **item_base,
			)
		lines = by_item.get(item.item_code, [])
		if not flt(item.cogs) or not lines:
			continue
		split = costing.split_to_sales(components, lines, precision)
		postings, center_cogs = {}, {}
		for line in lines:
			parts = split.get(line.sales_row_id, {})
			line_cogs = money(sum(parts.values()), precision)
			center = line.product_cost_center
			if center not in postings:
				postings[center] = key("ICP", plan.name, f"{item.item_code}:{center or ''}", "COGS")
			center_cogs[center] = center_cogs.get(center, 0) + line_cogs
			dims = {field: value for field, value in line.dims.items() if field not in ("source_doctype", "source_name", "source_row_id", "revision", "exchange_rate", "source_currency")}
			attribution = add(
				source_key=key("ICP", plan.name, f"{item.item_code}:{line.sales_row_id}", "COGS_SALE"), parent_key=postings[center],
				layer="ATTRIBUTION", event="COGS_SALE", source_row_id=item.name, receiving_cost_center=center, uom=item.stock_uom,
				source_amount=-line_cogs, signed_base_amount=-line_cogs, statement_line="COGS", coverage="COMPLETE", **base, **dims,
			)
			for component, amount in sorted(parts.items()):
				add(
					source_key=key("ICP", plan.name, f"{item.item_code}:{line.sales_row_id}:{component}", "COGS_COMPONENT"),
					parent_key=attribution, root_key=postings[center], layer="COMPONENT", event="COGS_COMPONENT", source_row_id=item.name,
					receiving_cost_center=center, uom=item.stock_uom, source_amount=-amount, signed_base_amount=-amount,
					statement_line=component, coverage="COMPLETE" if component != costing.OPENING else "UNIDENTIFIED", **base, **dims,
				)
		for center, posting in postings.items():
			amount = money(center_cogs[center], precision)
			add(
				source_key=posting, layer="POSTING", event="COGS", original_cost_center=center, source_amount=-amount,
				signed_base_amount=-amount, statement_line="COGS", coverage="ACCOUNT_PENDING", **item_base,
			)
	for item_code in sorted(set(by_item) - costed):
		issue("ITEM_WITHOUT_COST", "ERROR", _("Item {0} is sold this month and is not in the cost plan.").format(item_code), item_code)


# ---- identity
def _fingerprint(rows):
	"""Depends on what is planned, not on row order or on the user's language."""
	canonical = sorted(
		[None if row[field] is None else (repr(flt(row[field], 6)) if isinstance(row[field], (int, float)) else str(row[field])) for field in FINGERPRINT_FIELDS]
		for row in rows
	)
	return hashlib.sha256(json.dumps(canonical).encode()).hexdigest()


def _manifest_differences(given, resolved):
	given = frappe.parse_json(given) if isinstance(given, str) else given
	differences = []

	def note(period, message, ref=None):
		differences.append({"code": "MANIFEST_MISMATCH", "severity": "ERROR", "period_start": period, "message": message, "ref": ref})

	now = {month["period_start"]: month for month in resolved["months"]}
	then = {month.get("period_start"): month for month in (given.get("months") or [])}
	for period in sorted(set(now) | set(then)):
		if period not in now or period not in then:
			note(period, _("The manifest and the request cover different months."))
			continue
		for part in ("sales", "commercial"):
			old = {entry["name"] for entry in then[period].get(part) or []}
			new = {entry["name"] for entry in now[period].get(part) or []}
			for name in sorted(old - new):
				note(period, _("{0} of the manifest is no longer the approved document.").format(name), name)
			for name in sorted(new - old):
				note(period, _("{0} is approved now and is not in the manifest.").format(name), name)
		old_cost, new_cost = then[period].get("cost") or {}, now[period].get("cost") or {}
		if (old_cost.get("name"), old_cost.get("fingerprint")) != (new_cost.get("name"), new_cost.get("fingerprint")):
			note(period, _("The cost plan of the manifest ({0}) is not the approved one ({1}).").format(old_cost.get("name"), new_cost.get("name")), new_cost.get("name"))
	if not differences and given.get("fingerprint") and given["fingerprint"] != resolved["fingerprint"]:
		note(None, _("The same documents now give different figures. Preview again and review the change."))
	return differences
