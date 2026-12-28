"""Read and check the monthly cost file: one sheet of totals, one sheet of ready-made item shares.

Shares that arrive already split are imported once and never re-split here; each such total must equal
its shares plus its approved retained amount, to the cent. A total whose `allocation_basis` names a factor
is split by `revenue_budget.allocation` instead, and takes no shares from the file. An optional third
sheet, Items, brings the hours and the production of each item.
"""

import hashlib
import json
from decimal import Decimal

import frappe
from frappe import _
from frappe.utils import cstr, flt

from revenue_budget.allocation import ALLOWED, FROM_FILE, basis_of, is_automatic
from revenue_budget.budget_utils import money

TOTAL_COLUMNS = (
	"line_id", "source_ref", "account", "original_cost_center", "financial_cost_center", "cost_type", "treatment",
	"monthly_amount", "retained_amount", "retained_reason", "retained_destination",
	"allocation_basis",
)
SHARE_COLUMNS = (
	"share_id", "source_line_id", "item_code", "amount", "stock_uom", "quantity_basis", "quantity",
	"receiving_cost_center", "sales_row_id", "customer", "sales_channel",
)
ITEM_COLUMNS = ("item_code", "labour_hours", "machine_hours", "production_qty")
TREATMENTS = ("ELIGIBLE_CONVERSION", "SELLING")
BASES = ("GOOD_OUTPUT", "DIRECT_SALE", "SALES_VALUE")
CHANNELS = {"LOCAL": "Local", "EXPORT": "Export"}
# Where a retained amount may go. The plan books it as an expense of the period; any other destination
# (stock, a deferral) would need a posting this plan does not make, so it is refused instead of ignored.
PERIOD_EXPENSE = "Period expense"
DESTINATIONS = {name: PERIOD_EXPENSE for name in ("period expense", "expense of the period", "مصروف الفترة", "مصروف فترة")}


class Problems(list):
	def add(self, sheet, row_no, column, value, message):
		self.append(frappe._dict(sheet=sheet, row_no=row_no, column=column, value=cstr(value)[:140], message=message))

	def text(self, limit=25):
		lines = [f"{p.sheet} / {_('row')} {p.row_no} / {p.column}: {p.message}" + (f" [{p.value}]" if p.value else "") for p in self[:limit]]
		if len(self) > limit:
			lines.append(_("... and {0} more.").format(len(self) - limit))
		return "<br>".join(lines)


def read_workbook(content):
	"""The Totals, Shares and Items sheets as text tables; a missing one is empty. Formulas are read as text and refused later, never calculated."""
	from io import BytesIO

	from openpyxl import load_workbook

	book = load_workbook(BytesIO(content), read_only=True, data_only=False)
	sheets = {sheet.title.strip().lower(): sheet for sheet in book.worksheets}
	if "totals" not in sheets:
		frappe.throw(_("The cost file needs a sheet named Totals, and a sheet named Shares for the expenses split outside the system."))
	return tuple(
		[list(row) for row in sheets[name].iter_rows(values_only=True)] if name in sheets else []
		for name in ("totals", "shares", "items")
	)


def has_rows(table):
	return any(cstr(cell).strip() for row in table or [] for cell in row if cell is not None)


def to_rows(table, columns, required, sheet, problems):
	table = [row for row in table if any(cstr(cell).strip() for cell in row)]
	if not table:
		problems.add(sheet, 1, "", "", _("The sheet is missing or empty."))
		return []
	header = [cstr(cell).strip().lstrip("\ufeff").lower() for cell in table[0]]
	for column in required:
		if column not in header:
			problems.add(sheet, 1, column, "", _("Column is missing."))
	for column in header:
		if column and column not in columns:
			problems.add(sheet, 1, column, "", _("Unknown column."))
	if problems:
		return []
	rows = []
	for number, cells in enumerate(table[1:], start=2):
		row = frappe._dict(row_no=number)
		for column, cell in zip(header, cells):
			text = cstr(cell).strip() if cell is not None else ""
			if text.startswith("="):
				problems.add(sheet, number, column, text, _("Formulas are not accepted. Enter the value itself."))
				text = ""
			row[column] = text
		rows.append(row)
	return rows


def amount(row, column, sheet, problems, precision, required=False):
	text = row.get(column) or ""
	if text == "":
		if required:
			problems.add(sheet, row.row_no, column, "", _("A value is required."))
		return 0.0
	try:
		value = Decimal(text.replace(",", ""))
	except Exception:
		problems.add(sheet, row.row_no, column, text, _("Not a number."))
		return 0.0
	if value < 0:
		problems.add(sheet, row.row_no, column, text, _("Cannot be negative."))
	if precision is not None and value != value.quantize(Decimal(1).scaleb(-precision)):
		problems.add(sheet, row.row_no, column, text, _("More decimal places than the currency allows."))
	return float(value)


def destination(text):
	return DESTINATIONS.get(" ".join(cstr(text).replace("_", " ").split()).lower())


def resolve(doctype, number_field, text, company, cache):
	"""A full id of this company, or its exact number when that number is unique in the company."""
	key = (doctype, text)
	if key not in cache:
		found = frappe.get_all(doctype, filters={"name": text, "company": company}, fields=["name", "is_group"])
		if not found and text:
			found = frappe.get_all(doctype, filters={number_field: text, "company": company}, fields=["name", "is_group"], limit=2)
		cache[key] = found[0] if len(found) == 1 else None
	return cache[key]


def check(company, total_rows, share_rows, sales_lines, precision, problems):
	"""Validate both sheets together. Returns clean (totals, shares) ready to store."""
	cache, totals, shares = {}, {}, []
	for row in total_rows:
		no, sheet = row.row_no, "Totals"
		line_id = row.get("line_id")
		if not line_id:
			problems.add(sheet, no, "line_id", "", _("A value is required."))
		elif line_id in totals:
			problems.add(sheet, no, "line_id", line_id, _("Repeated line id."))
		account = resolve("Account", "account_number", row.get("account"), company, cache)
		if not account:
			problems.add(sheet, no, "account", row.get("account"), _("Account not found in this company."))
		elif account.is_group:
			problems.add(sheet, no, "account", row.get("account"), _("Use a ledger account, not a group."))
		centers = {}
		for column in ("original_cost_center", "financial_cost_center"):
			text = row.get(column) or (row.get("original_cost_center") if column == "financial_cost_center" else "")
			center = resolve("Cost Center", "cost_center_number", text, company, cache)
			if not center:
				problems.add(sheet, no, column, text, _("Cost center not found in this company."))
			elif center.is_group:
				problems.add(sheet, no, column, text, _("Use a detailed cost center, not a group."))
			centers[column] = center.name if center else None
		treatment = (row.get("treatment") or "").upper()
		if treatment not in TREATMENTS:
			problems.add(sheet, no, "treatment", row.get("treatment"), _("Use ELIGIBLE_CONVERSION or SELLING."))
		cost_type = (row.get("cost_type") or "").upper()
		if not cost_type:
			problems.add(sheet, no, "cost_type", "", _("A value is required."))
		elif cost_type in ("RAW", "PACK", "OPENING"):
			problems.add(sheet, no, "cost_type", cost_type, _("Materials come from the recipe or the item table, not from this file."))
		basis = basis_of(row.get("allocation_basis"))
		if treatment in ALLOWED and basis not in ALLOWED[treatment]:
			problems.add(sheet, no, "allocation_basis", row.get("allocation_basis"), _("For {0} use one of: {1}.").format(treatment, ", ".join(ALLOWED[treatment])))
		monthly = amount(row, "monthly_amount", sheet, problems, precision, required=True)
		retained = amount(row, "retained_amount", sheet, problems, precision)
		if retained and not (row.get("retained_reason") and row.get("retained_destination")):
			problems.add(sheet, no, "retained_reason", "", _("A retained amount needs a reason and a destination."))
		elif retained and not destination(row.retained_destination):
			problems.add(sheet, no, "retained_destination", row.retained_destination, _("Unknown destination. Use: {0}.").format(_(PERIOD_EXPENSE)))
		if retained > monthly:
			problems.add(sheet, no, "retained_amount", retained, _("More than the monthly amount."))
		if line_id and line_id not in totals:
			totals[line_id] = frappe._dict(
				row_no=no, line_id=line_id, source_ref=row.get("source_ref"), account=account.name if account else None,
				original_cost_center=centers["original_cost_center"], financial_cost_center=centers["financial_cost_center"],
				cost_type=cost_type, treatment=treatment, monthly_amount=monthly, retained_amount=retained,
				retained_reason=row.get("retained_reason"), retained_destination=destination(row.get("retained_destination")) or row.get("retained_destination"),
				allocation_basis=basis or FROM_FILE,
			)

	by_row_id = {line.sales_row_id: line for line in sales_lines}
	sold_items = {line.item_code for line in sales_lines}
	seen, shared, output = set(), {}, {}
	for row in share_rows:
		no, sheet = row.row_no, "Shares"
		share_id = row.get("share_id")
		if not share_id:
			problems.add(sheet, no, "share_id", "", _("A value is required."))
		elif share_id in seen:
			problems.add(sheet, no, "share_id", share_id, _("Repeated share id."))
		seen.add(share_id)
		total = totals.get(row.get("source_line_id"))
		if not total:
			problems.add(sheet, no, "source_line_id", row.get("source_line_id"), _("No total line with this id: the share is an orphan."))
		elif is_automatic(total):
			problems.add(sheet, no, "source_line_id", total.line_id, _("This expense is split by {0}. Remove its shares, or set its basis to From File.").format(_(total.allocation_basis)))
		item = frappe.db.get_value("Item", row.get("item_code"), ["name", "stock_uom"], as_dict=True) if row.get("item_code") else None
		if not item:
			problems.add(sheet, no, "item_code", row.get("item_code"), _("Item code not found."))
		elif row.get("stock_uom") and row.stock_uom != item.stock_uom:
			problems.add(sheet, no, "stock_uom", row.stock_uom, _("The item's stock unit is {0}.").format(item.stock_uom))
		value = amount(row, "amount", sheet, problems, precision, required=True)
		quantity = amount(row, "quantity", sheet, problems, None)
		basis = (row.get("quantity_basis") or "").upper()
		if basis and basis not in BASES:
			problems.add(sheet, no, "quantity_basis", row.quantity_basis, _("Use GOOD_OUTPUT, DIRECT_SALE or SALES_VALUE."))
		center = None
		if row.get("receiving_cost_center"):
			center = resolve("Cost Center", "cost_center_number", row.receiving_cost_center, company, cache)
			if not center or center.is_group:
				problems.add(sheet, no, "receiving_cost_center", row.receiving_cost_center, _("Detailed cost center not found in this company."))
		channel = CHANNELS.get((row.get("sales_channel") or "").upper())
		if row.get("sales_channel") and not channel:
			problems.add(sheet, no, "sales_channel", row.sales_channel, _("Use LOCAL or EXPORT."))
		customer = None
		if row.get("customer"):
			names = frappe.get_all("Customer", filters={"name": row.customer}, pluck="name") or frappe.get_all(
				"Customer", filters={"customer_name": row.customer}, pluck="name", limit=2
			)
			customer = names[0] if len(names) == 1 else None
			if not customer:
				problems.add(sheet, no, "customer", row.customer, _("Customer not found or ambiguous."))
		sale = None
		if row.get("sales_row_id"):
			sale = by_row_id.get(row.sales_row_id)
			if not sale:
				problems.add(sheet, no, "sales_row_id", row.sales_row_id, _("No approved sales line with this id in the month."))
			elif item and sale.item_code != item.name:
				problems.add(sheet, no, "sales_row_id", row.sales_row_id, _("That sales line is for item {0}.").format(sale.item_code))
			elif customer and sale.customer != customer:
				problems.add(sheet, no, "customer", row.customer, _("That sales line belongs to customer {0}.").format(sale.customer))
			elif channel and sale.sales_channel != channel:
				problems.add(sheet, no, "sales_channel", row.sales_channel, _("That sales line is {0}.").format(sale.sales_channel))
		if total and total.treatment == "ELIGIBLE_CONVERSION":
			if row.get("sales_row_id") or customer:
				problems.add(sheet, no, "sales_row_id", row.get("sales_row_id"), _("A conversion share belongs to an item, not to a sale."))
			if basis == "GOOD_OUTPUT" and item:
				if output.setdefault(item.name, quantity) != quantity:
					problems.add(sheet, no, "quantity", row.get("quantity"), _("Good output of item {0} is {1} on another row.").format(item.name, output[item.name]))
		if total and total.treatment == "SELLING" and item and not sale and item.name not in sold_items:
			problems.add(sheet, no, "item_code", item.name, _("Selling cost for an item with no approved sales this month."))
		if total:
			shared[total.line_id] = shared.get(total.line_id, 0) + value
		shares.append(
			frappe._dict(
				share_id=share_id, source_line_id=row.get("source_line_id"), item_code=item.name if item else None, amount=value,
				stock_uom=item.stock_uom if item else None, quantity_basis=basis or None, quantity=quantity,
				receiving_cost_center=center.name if center else None, sales_row_id=row.get("sales_row_id") or None,
				customer=customer or (sale.customer if sale else None), sales_channel=channel or (sale.sales_channel if sale else None),
			)
		)

	for total in totals.values():
		if is_automatic(total):
			continue
		expected = money(total.monthly_amount - total.retained_amount, precision)
		actual = money(shared.get(total.line_id, 0), precision)
		if expected != actual:
			problems.add(
				"Totals", total.row_no, "monthly_amount", total.monthly_amount,
				_("Total {0} less retained {1} is {2}, but its shares add up to {3}: a difference of {4}.").format(
					total.monthly_amount, total.retained_amount, expected, actual, money(actual - expected, precision)
				),
			)
	return list(totals.values()), shares


def check_items(rows, shares, problems):
	"""Clean {item: {field: value}} of the Items sheet. A cell left empty is not in the result, so it changes nothing."""
	sheet, items = "Items", {}
	output = {share.item_code: share.quantity for share in shares if share.quantity_basis == "GOOD_OUTPUT"}
	for row in rows:
		code = frappe.db.get_value("Item", row.get("item_code")) if row.get("item_code") else None
		if not code:
			problems.add(sheet, row.row_no, "item_code", row.get("item_code"), _("Item code not found."))
			continue
		if code in items:
			problems.add(sheet, row.row_no, "item_code", code, _("The item appears twice in this sheet."))
		items[code] = {
			column: amount(row, column, sheet, problems, None) for column in ITEM_COLUMNS[1:] if (row.get(column) or "") != ""
		}
		produced = items[code].get("production_qty")
		if produced is not None and code in output and output[code] != produced:
			problems.add(sheet, row.row_no, "production_qty", produced, _("Good output of item {0} is {1} in the Shares sheet.").format(code, output[code]))
	return items


def content_hash(totals, shares):
	"""The same lines and shares give the same hash whatever the order of the rows."""
	payload = {
		"totals": sorted(
			[t.line_id, t.account, t.original_cost_center, t.financial_cost_center, t.cost_type, t.treatment,
			 repr(flt(t.monthly_amount, 6)), repr(flt(t.retained_amount, 6)), t.retained_reason or "", t.retained_destination or "",
			 *([t.allocation_basis] if is_automatic(t) else [])]
			for t in totals
		),
		"shares": sorted(
			[s.share_id, s.source_line_id, s.item_code, repr(flt(s.amount, 6)), s.quantity_basis or "", repr(flt(s.quantity, 6)),
			 s.receiving_cost_center or "", s.sales_row_id or "", s.customer or "", s.sales_channel or ""]
			for s in shares
		),
	}
	return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
