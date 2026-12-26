"""Read a month's sales plan from a file or from an earlier month, as rows ready to become draft budgets.

Nothing here writes to the database. Every problem is reported with its row number and column so
the user can fix the file; one problem stops the whole import.
"""

import hashlib
import json
from decimal import ROUND_HALF_UP, Decimal

import frappe
from frappe import _
from frappe.utils import cint, cstr, flt, getdate

from revenue_budget.budget_utils import MONTHS, currency_precision, get_settings, last_is_export, money, period_dates

BUDGET = "Customer Revenue Budget"
COLUMNS = (
	"source_row_id", "company", "fiscal_year", "budget_month", "customer", "customer_category", "item_code",
	"sales_channel", "uom", "planned_qty", "currency", "exchange_rate", "planned_rate", "discount_mode",
	"discount_value", "planned_return_quantity", "source_value", "source_value_basis",
)
REQUIRED_COLUMNS = ("customer", "item_code", "planned_qty", "planned_rate")
NUMBERS = ("planned_qty", "exchange_rate", "planned_rate", "discount_value", "planned_return_quantity", "source_value")
DISCOUNT_MODES = {"PERCENT": "Percent", "UNIT_AMOUNT": "Unit Amount", "UNIT AMOUNT": "Unit Amount"}
VALUE_BASES = ("GROSS", "NET_EXCL_TAX")


class Problems(list):
	def add(self, row_no, column, value, message):
		self.append(frappe._dict(row_no=row_no, column_name=column, value=cstr(value)[:140], message=message))


def read_table(content, filename):
	"""Return the cells of the first sheet as text, exactly as typed. Formulas are never evaluated."""
	if filename.lower().endswith((".xlsx", ".xlsm")):
		from io import BytesIO

		from openpyxl import load_workbook

		sheet = load_workbook(BytesIO(content), read_only=True, data_only=False).worksheets[0]
		return [list(row) for row in sheet.iter_rows(values_only=True)]
	if filename.lower().endswith(".csv"):
		from frappe.utils.csvutils import read_csv_content

		return read_csv_content(content)
	frappe.throw(_("Use an Excel (.xlsx) or CSV file."))


def rows_from_table(table, problems):
	table = [row for row in table if any(cstr(cell).strip() for cell in row)]
	if not table:
		problems.add(0, "", "", _("The file is empty."))
		return []
	header = [cstr(cell).strip().lstrip("\ufeff").lower() for cell in table[0]]
	for column in REQUIRED_COLUMNS:
		if column not in header:
			problems.add(1, column, "", _("Column {0} is missing.").format(column))
	for column in header:
		if column and column not in COLUMNS:
			problems.add(1, column, "", _("Unknown column {0}.").format(column))
	if len(set(header)) != len(header):
		problems.add(1, "", "", _("A column is repeated in the header."))
	if problems:
		return []
	rows = []
	for number, cells in enumerate(table[1:], start=2):
		row = frappe._dict(row_no=number)
		for column, cell in zip(header, cells):
			if not column:
				continue
			text = cstr(cell).strip() if cell is not None else ""
			if text.startswith("="):
				problems.add(number, column, text, _("Formulas are not accepted. Enter the value itself."))
				text = ""
			row[column] = text
		rows.append(row)
	return rows


def number(row, column, problems, default=None):
	text = row.get(column) or ""
	if text == "":
		return default
	try:
		return float(Decimal(text.replace(",", "")))
	except Exception:
		problems.add(row.row_no, column, text, _("Not a number."))
		return default


def matches_month(text, month, start):
	text = text.strip()
	if text.lower() == month.lower():
		return True
	if text.isdigit():
		return int(text) == start.month
	return text in (start.strftime("%Y-%m"), start.strftime("%m-%Y"), start.strftime("%Y/%m"))


def normalize(rows, header, problems):
	"""Check every row against the import header and master data; return lines in stock units."""
	start, end = period_dates(header.fiscal_year, header.budget_month)
	company_currency = frappe.get_cached_value("Company", header.company, "default_currency")
	permitted_customers = {}
	lines, seen_ids, seen_items = [], {}, {}

	for row in rows:
		before = len(problems)
		no = row.row_no
		if row.get("company") and row.company != header.company:
			problems.add(no, "company", row.company, _("Differs from the import company {0}.").format(header.company))
		if row.get("fiscal_year") and row.fiscal_year != header.fiscal_year and row.fiscal_year not in (
			str(start.year), str(end.year)
		):
			problems.add(no, "fiscal_year", row.fiscal_year, _("Differs from the import fiscal year."))
		if row.get("budget_month") and not matches_month(row.budget_month, header.budget_month, start):
			problems.add(no, "budget_month", row.budget_month, _("Differs from the import month."))

		customer = resolve_customer(row.get("customer"), permitted_customers)
		if not customer:
			problems.add(no, "customer", row.get("customer"), _("Customer not found, ambiguous, or outside your permission."))
		item = frappe.db.get_value(
			"Item", row.get("item_code"), ["name", "stock_uom", "disabled", "is_sales_item"], as_dict=True
		) if row.get("item_code") else None
		if not item:
			problems.add(no, "item_code", row.get("item_code"), _("Item code not found."))
		elif item.disabled:
			problems.add(no, "item_code", row.item_code, _("Item is disabled."))

		qty = number(row, "planned_qty", problems)
		rate = number(row, "planned_rate", problems)
		discount = number(row, "discount_value", problems, 0)
		returns = number(row, "planned_return_quantity", problems, 0)
		source_value = number(row, "source_value", problems)
		exchange_rate = number(row, "exchange_rate", problems)
		if qty is None or qty <= 0:
			problems.add(no, "planned_qty", row.get("planned_qty"), _("Quantity must be above zero."))
		if rate is None or rate < 0:
			problems.add(no, "planned_rate", row.get("planned_rate"), _("Price is required and cannot be negative."))

		currency = row.get("currency") or company_currency
		if not frappe.db.exists("Currency", currency):
			problems.add(no, "currency", currency, _("Currency not found."))
		if exchange_rate is None:
			if currency != company_currency:
				problems.add(no, "exchange_rate", "", _("Exchange rate is required for a foreign currency."))
			exchange_rate = 1
		elif exchange_rate <= 0 or (currency == company_currency and exchange_rate != 1):
			problems.add(no, "exchange_rate", row.exchange_rate, _("Exchange rate must be positive, and 1 for the company currency."))

		mode_text = (row.get("discount_mode") or "").upper()
		mode = DISCOUNT_MODES.get(mode_text)
		if not mode:
			if mode_text or discount:
				problems.add(no, "discount_mode", row.get("discount_mode"), _("Use PERCENT or UNIT_AMOUNT. A discount without a mode is ambiguous."))
			mode = "Percent"
		if discount < 0 or (mode == "Percent" and discount > 100) or (mode == "Unit Amount" and rate is not None and discount > rate):
			problems.add(no, "discount_value", row.get("discount_value"), _("Discount is outside the allowed range."))

		channel_text = (row.get("sales_channel") or "").upper()
		if channel_text not in ("", "LOCAL", "EXPORT"):
			problems.add(no, "sales_channel", row.sales_channel, _("Use LOCAL or EXPORT."))
		basis = (row.get("source_value_basis") or "").upper()
		if source_value is not None and basis not in VALUE_BASES:
			problems.add(no, "source_value_basis", row.get("source_value_basis"), _("Say whether the value is GROSS or NET_EXCL_TAX."))

		factor = 1.0
		if item and row.get("uom") and row.uom != item.stock_uom:
			factor = flt(frappe.db.get_value("UOM Conversion Detail", {"parent": item.name, "uom": row.uom}, "conversion_factor"))
			if not factor:
				problems.add(no, "uom", row.uom, _("Item {0} has no conversion from {1} to {2}.").format(item.name, row.uom, item.stock_uom))
				factor = 1.0

		source_id = row.get("source_row_id")
		if source_id:
			if source_id in seen_ids:
				problems.add(no, "source_row_id", source_id, _("Already used in row {0}.").format(seen_ids[source_id]))
			seen_ids[source_id] = no
		if customer and item:
			key = (customer, item.name)
			if key in seen_items:
				problems.add(no, "item_code", item.name, _("Same customer and item as row {0}. An item appears once per budget.").format(seen_items[key]))
			seen_items[key] = no
		if len(problems) > before:
			continue

		precision = currency_precision(currency)
		gross = money(qty * rate, precision)
		line_discount = money(qty * discount, precision) if mode == "Unit Amount" else money(gross * discount / 100, precision)
		if source_value is not None:
			computed = gross if basis == "GROSS" else money(gross - line_discount, precision)
			if abs(computed - source_value) > 10 ** -precision / 2 + 1e-9:
				problems.add(no, "source_value", row.source_value, _("The file says {0} but quantity, price and discount give {1} ({2}).").format(source_value, computed, basis))
				continue
		stock_qty = qty * factor
		if returns < 0 or returns * factor > stock_qty:
			problems.add(no, "planned_return_quantity", row.get("planned_return_quantity"), _("Return must be between zero and the quantity."))
			continue
		lines.append(
			frappe._dict(
				row_no=no, source_row_id=source_id, customer=customer, customer_category=row.get("customer_category"),
				is_export=None if not channel_text else cint(channel_text == "EXPORT"),
				currency=currency, exchange_rate=exchange_rate, item_code=item.name,
				planned_qty=stock_qty, planned_rate=rate / factor, discount_mode=mode,
				discount_unit_amount=discount / factor if mode == "Unit Amount" else 0,
				planned_discount_percentage=discount if mode == "Percent" else 0,
				planned_return_quantity=returns * factor,
				source_uom=row.get("uom") if factor != 1 else None, source_qty=qty if factor != 1 else 0,
				conversion_factor=factor if factor != 1 else 0,
			)
		)
	return lines


def resolve_customer(text, cache):
	"""Exact id, or an exact and unique customer name, among the customers the user may read."""
	if not text:
		return None
	if text not in cache:
		names = frappe.get_list("Customer", filters={"name": text}, pluck="name", limit_page_length=2)
		if not names:
			names = frappe.get_list("Customer", filters={"customer_name": text, "disabled": 0}, pluck="name", limit_page_length=2)
		cache[text] = names[0] if len(names) == 1 else None
	return cache[text]


def group_by_customer(lines, header, problems):
	"""One draft per customer: its header values must agree on every row of that customer."""
	groups = {}
	for line in lines:
		groups.setdefault(line.customer, []).append(line)
	result = []
	for customer, rows in groups.items():
		first = rows[0]
		for field, label in (("currency", "currency"), ("exchange_rate", "exchange_rate")):
			for line in rows:
				if line[field] != first[field]:
					problems.add(line.row_no, label, line[field], _("Differs from row {0} of the same customer. A budget has one currency and one rate.").format(first.row_no))
		channels = {line.is_export for line in rows if line.is_export is not None}
		if len(channels) > 1:
			problems.add(first.row_no, "sales_channel", "", _("Customer {0} has both LOCAL and EXPORT rows. A budget is one or the other.").format(customer))
		is_export = channels.pop() if len(channels) == 1 else cint(last_is_export(header.company, customer))
		categories = {line.customer_category for line in rows if line.customer_category}
		category = None
		if len(categories) > 1:
			problems.add(first.row_no, "customer_category", "", _("Customer {0} has more than one category.").format(customer))
		elif categories:
			category = categories.pop()
			category_company = frappe.db.get_value("Revenue Budget Customer Category", category, "company")
			if not frappe.db.exists("Revenue Budget Customer Category", category):
				problems.add(first.row_no, "customer_category", category, _("Customer category not found."))
			elif category_company and category_company != header.company:
				problems.add(first.row_no, "customer_category", category, _("Category belongs to another company."))
		else:
			category = frappe.db.get_value(
				BUDGET, {"company": header.company, "customer": customer, "docstatus": ["<", 2]}, "customer_category",
				order_by="period_start desc, revision_no desc",
			)
			if not category:
				problems.add(first.row_no, "customer_category", "", _("Customer {0} has no earlier budget, so the category is required.").format(customer))
		result.append(
			frappe._dict(
				customer=customer, customer_category=category, is_export=is_export,
				currency=first.currency, exchange_rate=first.exchange_rate, lines=rows,
			)
		)
	return sorted(result, key=lambda group: group.customer)


def groups_from_month(header, source_fiscal_year, source_month, qty_percent, rate_percent, problems):
	"""Copy the readable approved budgets of another month, optionally changed by a percentage."""
	filters = {
		"company": header.company, "fiscal_year": source_fiscal_year, "budget_month": source_month,
		"docstatus": 1, "budget_status": "Active",
	}
	everything = frappe.get_all(BUDGET, filters=filters, pluck="name")
	names = frappe.get_list(BUDGET, filters=filters, pluck="name", limit_page_length=0, order_by="customer asc")
	if not names:
		problems.add(0, "source_month", source_month, _("No approved budgets you can read in the source month."))
	whole_units = cint(get_settings().whole_unit_quantities)
	qty_factor, rate_factor = 1 + flt(qty_percent) / 100, 1 + flt(rate_percent) / 100
	groups = []
	for name in names:
		budget = frappe.get_doc(BUDGET, name)
		precision = currency_precision(budget.currency)
		lines = []
		for row in budget.items:
			qty = scale_quantity(row.planned_qty, qty_factor, row.uom, whole_units)
			if qty <= 0:
				continue
			rate = money(flt(row.planned_rate) * rate_factor, precision) if flt(rate_percent) else flt(row.planned_rate)
			unit = min(flt(row.discount_unit_amount), rate) if row.discount_mode == "Unit Amount" else 0
			lines.append(
				frappe._dict(
					row_no=row.idx, source_row_id=None, customer=budget.customer, item_code=row.item_code,
					planned_qty=qty, planned_rate=rate, discount_mode=row.discount_mode or "Percent",
					discount_unit_amount=unit,
					planned_discount_percentage=flt(row.planned_discount_percentage) if row.discount_mode != "Unit Amount" else 0,
					planned_return_quantity=min(scale_quantity(row.planned_return_quantity, qty_factor, row.uom, whole_units), qty),
					source_uom=None, source_qty=0, conversion_factor=0,
				)
			)
		if lines:
			groups.append(
				frappe._dict(
					customer=budget.customer, customer_category=budget.customer_category, is_export=cint(budget.is_export),
					currency=budget.currency, exchange_rate=flt(budget.exchange_rate), lines=lines,
				)
			)
	return groups, len(everything) - len(names)


def scale_quantity(value, factor, uom, whole_units):
	if factor == 1 or not flt(value):
		return flt(value)
	scaled = Decimal(str(flt(value))) * Decimal(str(factor))
	whole = whole_units and frappe.get_cached_value("UOM", uom, "must_be_whole_number")
	return float(scaled.quantize(Decimal(1) if whole else Decimal("0.001"), rounding=ROUND_HALF_UP))


def content_hash(header, groups):
	"""Same plan content gives the same hash, whatever the row order or the file format."""
	payload = {
		"company": header.company, "fiscal_year": header.fiscal_year, "budget_month": header.budget_month,
		"budgets": [
			[
				group.customer, group.customer_category, group.is_export, group.currency, repr(flt(group.exchange_rate, 9)),
				sorted(
					[
						line.item_code, repr(flt(line.planned_qty, 6)), repr(flt(line.planned_rate, 9)), line.discount_mode,
						repr(flt(line.discount_unit_amount, 9)), repr(flt(line.planned_discount_percentage, 6)),
						repr(flt(line.planned_return_quantity, 6)),
					]
					for line in group.lines
				),
			]
			for group in sorted(groups, key=lambda group: group.customer)
		],
	}
	return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
