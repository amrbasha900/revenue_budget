"""Shared helpers for revenue budgets: periods, channel, snapshots, series guard and rounding."""

import re
from decimal import ROUND_HALF_UP, Decimal

import frappe
from frappe import _
from frappe.utils import add_months, cint, flt, get_last_day, getdate

MONTHS = [
	"January", "February", "March", "April", "May", "June",
	"July", "August", "September", "October", "November", "December",
]
CHANNELS = ("Local", "Export")


def month_no(month):
	if month not in MONTHS:
		frappe.throw(_("Invalid budget month: {0}").format(month))
	return MONTHS.index(month) + 1


def period_dates(fiscal_year, month):
	"""Return (start, end) of the budget month inside the fiscal year.

	The year comes from the fiscal year dates, not from its name, so non-calendar years work.
	"""
	number = month_no(month)
	dates = frappe.get_cached_value("Fiscal Year", fiscal_year, ["year_start_date", "year_end_date"], as_dict=True)
	if not dates or not dates.year_start_date:
		frappe.throw(_("Fiscal Year {0} was not found.").format(fiscal_year))
	start = getdate(dates.year_start_date).replace(day=1)
	end = getdate(dates.year_end_date)
	cursor = start
	while cursor <= end:
		if cursor.month == number:
			return cursor, getdate(get_last_day(cursor))
		cursor = getdate(add_months(cursor, 1))
	frappe.throw(_("Month {0} is outside fiscal year {1}.").format(_(month), fiscal_year))


def series_key(company, customer, fiscal_year, budget_month):
	return "|".join([company or "", customer or "", fiscal_year or "", budget_month or ""])


def get_settings():
	return frappe.get_cached_doc("Revenue Budget Settings")


COMPANY_SETTINGS = ("material_price_list", "raw_material_item_group", "packing_item_group")


def company_settings(company):
	"""The material settings of one company. A value its row leaves empty comes from the general defaults."""
	settings = get_settings()
	own = next((row for row in settings.get("companies") or [] if row.company == company), None)
	result = frappe._dict({key: (own and own.get(key)) or settings.get(key) for key in COMPANY_SETTINGS})
	# A manufacturing policy is local to the company, never a general material default.
	result.require_bom_mass_balance = (own and own.get("require_bom_mass_balance")) or "Off"
	return result


def channel_of(is_export):
	return "Export" if cint(is_export) else "Local"


def last_is_export(company, customer, exclude=None):
	"""Is Export of the customer's most recent budget, or None when the customer has none."""
	rows = frappe.get_all(
		"Customer Revenue Budget",
		filters={"company": company, "customer": customer, "name": ["!=", exclude or ""], "docstatus": ["<", 2]},
		fields=["is_export"],
		order_by="period_start desc, revision_no desc",
		limit=1,
	)
	return cint(rows[0].is_export) if rows else None


def item_defaults(item_code, company, item_group=None, brand=None):
	"""Selling cost center and income account for a sale line.

	The item's own defaults for the company win; the item group fills whatever the item leaves
	empty, then the brand fills what is still empty, the order ERPNext uses on a sales invoice.
	A value nobody has set yet stays empty.
	"""
	result = frappe._dict(cost_center=None, income_account=None)
	for parenttype, parent in (("Item", item_code), ("Item Group", item_group), ("Brand", brand)):
		if not parent or (result.cost_center and result.income_account):
			continue
		row = frappe.db.get_value(
			"Item Default",
			{"parenttype": parenttype, "parent": parent, "company": company},
			["selling_cost_center", "income_account"],
			as_dict=True,
		)
		if row:
			result.cost_center = result.cost_center or row.selling_cost_center
			result.income_account = result.income_account or row.income_account
	return result


def new_sales_row_id():
	return "SR-" + frappe.generate_hash(length=10).upper()


def money(value, precision=2):
	"""Round half up at the document boundary, away from binary float noise."""
	quantum = Decimal(1).scaleb(-cint(precision))
	return float(Decimal(str(flt(value, cint(precision) + 4))).quantize(quantum, rounding=ROUND_HALF_UP))


def allocate(total, weights, precision=2):
	"""Split total over weights; leftover cents go to the largest remainder, then to key order.

	weights is a list of (key, weight). Returns {key: amount} that sums exactly to total.
	"""
	precision = cint(precision)
	quantum = Decimal(1).scaleb(-precision)
	total_d = Decimal(str(flt(total, precision))).quantize(quantum, rounding=ROUND_HALF_UP)
	positive = [(key, Decimal(str(flt(weight)))) for key, weight in weights if flt(weight) > 0]
	result = {key: 0.0 for key, _weight in weights}
	base = sum(weight for _key, weight in positive)
	if not positive or not base or not total_d:
		return result
	sign = -1 if total_d < 0 else 1
	remaining = abs(total_d)
	shares = []
	for key, weight in positive:
		exact = remaining * weight / base
		floor = (exact / quantum).to_integral_value(rounding="ROUND_FLOOR") * quantum
		shares.append([key, floor, exact - floor])
	leftover = int(((remaining - sum(s[1] for s in shares)) / quantum).to_integral_value())
	order = sorted(shares, key=lambda s: (-s[2], str(s[0])))
	for index in range(leftover):
		order[index % len(order)][1] += quantum
	for key, amount, _fraction in shares:
		result[key] = float(amount * sign)
	return result


def company_abbr(company):
	abbr = frappe.get_cached_value("Company", company, "abbr") or company
	return re.sub(r"[^\w]+", "", abbr, flags=re.UNICODE)[:12] or "CO"


def lock_series(company, customer, fiscal_year, budget_month):
	"""Return the series guard row locked for update, creating it on first use.

	Every approval, revision and cancellation of a customer month goes through this lock, so two
	sessions cannot activate two revisions of the same series.
	"""
	key = series_key(company, customer, fiscal_year, budget_month)
	name = frappe.db.get_value("Revenue Budget Series", {"series_key": key}, "name", for_update=True)
	if not name:
		name = _create_series(key, company, customer, fiscal_year, budget_month)
	return frappe.get_doc("Revenue Budget Series", name)


def _create_series(key, company, customer, fiscal_year, budget_month):
	from frappe.model.naming import make_autoname

	start, _end = period_dates(fiscal_year, budget_month)
	existing = frappe.db.sql(
		"""select max(revision_no), max(case when budget_status='Active' and docstatus=1 then name end)
		from `tabCustomer Revenue Budget` where series_key=%s""",
		key,
	)[0]
	doc = frappe.new_doc("Revenue Budget Series")
	doc.update(
		{
			"series_key": key,
			"company": company,
			"customer": customer,
			"fiscal_year": fiscal_year,
			"budget_month": budget_month,
			"last_revision_no": cint(existing[0]),
			"active_budget": existing[1],
		}
	)
	doc.name = make_autoname(f"RBS-{company_abbr(company)}-{start.year}-{start.month:02d}-.#####")
	doc.flags.ignore_permissions = True
	try:
		frappe.db.savepoint("rb_series_create")
		doc.db_insert()
	except (frappe.DuplicateEntryError, frappe.UniqueValidationError):
		# Another session created the same series first: wait for it and use its row.
		frappe.db.rollback(save_point="rb_series_create")
		name = frappe.db.get_value("Revenue Budget Series", {"series_key": key}, "name", for_update=True)
		if not name:
			raise
		return name
	return frappe.db.get_value("Revenue Budget Series", {"series_key": key}, "name", for_update=True)


def currency_precision(currency=None):
	"""Decimal places for money in the given currency, following the site's settings."""
	from frappe.utils.data import get_number_format_info

	configured = frappe.db.get_default("currency_precision")
	if configured not in (None, ""):
		return cint(configured)
	number_format = (
		(currency and frappe.get_cached_value("Currency", currency, "number_format"))
		or frappe.db.get_default("number_format")
		or "#,###.##"
	)
	return cint(get_number_format_info(number_format)[2])
