import hashlib
import json

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_days, cint, cstr, flt, now_datetime
from frappe.utils.nestedset import get_descendants_of

from revenue_budget import allocation, cost_file, costing, mass_balance, material_prices
from revenue_budget.budget_utils import company_abbr, company_settings, currency_precision, get_settings, money, period_dates
from revenue_budget.plan_bom import PlanBOMs, warn_repeated
from revenue_budget.plan_data import approved_sales, sales_fingerprint

DOCTYPE = "Item Cost Plan"
ITEM_INPUTS = (
	"item_code", "material_source", "raw_unit_cost", "pack_unit_cost", "opening_qty", "opening_value",
	"target_closing_qty", "production_qty", "cogs", "closing_value", "components",
)
MANUAL, FROM_ITEMS_SHEET = "Manual", "Items sheet"


def material_groups(company):
	"""The raw and packing item groups of the company, each with its subgroups. The inner one wins when nested."""
	settings = company_settings(company)
	raw, packing = (
		{group, *get_descendants_of("Item Group", group)} if group else set()
		for group in (settings.raw_material_item_group, settings.packing_item_group)
	)
	if settings.raw_material_item_group in packing:
		packing -= raw
	return raw, packing


def sold_quantities(sales):
	sold = {}
	for line in sales:
		sold[line.item_code] = sold.get(line.item_code, 0) + line.net_qty
	return sold


class ItemCostPlan(Document):
	"""One approved cost sheet per company and month: expenses, their item shares, and item costing."""

	def autoname(self):
		start, _end = period_dates(self.fiscal_year, self.budget_month)
		frappe.db.sql("select name from `tabCompany` where name=%s for update", self.company)
		same_month = {"company": self.company, "fiscal_year": self.fiscal_year, "budget_month": self.budget_month}
		if frappe.db.exists(DOCTYPE, {**same_month, "docstatus": 0}):
			frappe.throw(_("A draft cost plan already exists for this company and month."))
		active = frappe.db.get_value(DOCTYPE, {**same_month, "plan_status": "Active"}, ["name", "revision_no"], as_dict=True)
		if active and self.supersedes != active.name:
			frappe.throw(_("Cost plan {0} is active for this month. Create a revision from it.").format(active.name))
		last = frappe.db.sql(
			"select max(revision_no) from `tabItem Cost Plan` where company=%s and fiscal_year=%s and budget_month=%s",
			(self.company, self.fiscal_year, self.budget_month),
		)[0][0]
		self.revision_no = cint(last) + 1
		self.name = f"ICP-{company_abbr(self.company)}-{start.year}-{start.month:02d}-V{self.revision_no}"

	def validate(self):
		old = self.get_doc_before_save()
		if old and old.docstatus == 1:
			frappe.throw(_("An approved cost plan cannot be changed. Create a revision."))
		if self.plan_status != "Draft":
			frappe.throw(_("Status is managed by the system."))
		self.period_start, self.period_end = period_dates(self.fiscal_year, self.budget_month)
		self.currency = frappe.get_cached_value("Company", self.company, "default_currency")
		self.prepared_by = self.prepared_by or frappe.session.user
		if self.supersedes and not (self.revision_reason or "").strip():
			frappe.throw(_("A revision needs a reason."))
		if self.is_new() and not self.material_price_list:
			self.material_price_list = material_prices.default_price_list(self.company)
		self.recalculate()

	# ---- calculation
	def recalculate(self):
		precision = currency_precision(self.currency)
		sales = approved_sales(self.company, self.fiscal_year, self.budget_month)
		problems = cost_file.Problems()
		# Shares the system wrote are worked out again below; only shares made outside are checked as they came.
		automatic = {row.line_id for row in self.totals if allocation.is_automatic(row)}
		calculated = {row.share_id: row for row in self.shares if row.is_calculated}
		self.set_shares([row for row in self.shares if not row.is_calculated and row.source_line_id not in automatic])
		totals, shares = cost_file.check(
			self.company, self.as_text_rows("totals", cost_file.TOTAL_COLUMNS),
			self.as_text_rows("shares", cost_file.SHARE_COLUMNS), sales, precision, problems,
		)
		if problems:
			frappe.throw(problems.text(), title=_("The cost plan has {0} problems").format(len(problems)))
		for row, clean in zip(self.totals, totals):
			row.update({key: value for key, value in clean.items() if key != "row_no"})
		for row, clean in zip(self.shares, shares):
			row.update(clean)
		self.file_hash = cost_file.content_hash(totals, shares)
		self.sales_fingerprint = sales_fingerprint(sales)
		previous = self.previous_plan()
		opening = self.prepare_items(totals, shares, sales, previous)
		added = self.split_expenses(sales, precision, calculated)
		self.cost_items(totals, [*shares, *added], sales, precision, opening)
		self.total_conversion = sum(flt(t.monthly_amount) for t in totals if t.treatment == "ELIGIBLE_CONVERSION")
		self.total_selling = sum(flt(t.monthly_amount) for t in totals if t.treatment == "SELLING")
		self.total_retained = sum(flt(t.retained_amount) for t in totals)
		self.total_production_value = sum(flt(row.production_value) for row in self.items)
		self.total_cogs = sum(flt(row.cogs) for row in self.items)
		self.total_closing_value = sum(flt(row.closing_value) for row in self.items)
		self.issues_count = len([row for row in [*self.totals, *self.items] if row.exception])
		payload = [self.file_hash, self.sales_fingerprint, sorted([cstr(row.get(key)) for key in ITEM_INPUTS] for row in self.items)]
		if added:
			payload.append(sorted([share.share_id, repr(flt(share.amount, 6)), repr(flt(share.basis_qty, 6))] for share in added))
		self.fingerprint = hashlib.sha256(json.dumps(payload).encode()).hexdigest()

	def as_text_rows(self, table, columns):
		rows = []
		for row in self.get(table):
			values = frappe._dict(row_no=row.idx)
			for column in columns:
				value = row.get(column)
				values[column] = "" if value is None else (repr(value) if isinstance(value, float) else cstr(value))
			rows.append(values)
		return rows

	def set_shares(self, rows):
		self.set("shares", rows)
		for number, row in enumerate(self.shares, start=1):
			row.idx = number

	def prepare_items(self, totals, shares, sales, previous):
		"""One row per item with its opening stock and production, which the split and the costing both need.

		`shares` are those made outside the system. Returns {item: last month's row} of the items with an opening."""
		factory = {total.line_id for total in totals if total.treatment == "ELIGIBLE_CONVERSION"}
		charged = {share.item_code for share in shares if share.source_line_id in factory}
		output = {
			share.item_code: flt(share.quantity) for share in shares
			if share.source_line_id in factory and share.quantity_basis == "GOOD_OUTPUT"
		}
		sold = sold_quantities(sales)
		opening = {row.item_code: row for row in previous.items if flt(row.closing_qty) or flt(row.closing_value)} if previous else {}
		rows = {row.item_code: row for row in self.items}
		if len(rows) != len(self.items):
			frappe.throw(_("An item appears twice in the item costing table."))
		for item_code in sorted({*sold, *charged, *opening} - set(rows)):
			source = "Price List" if self.material_price_list else "Manual"
			rows[item_code] = self.append("items", {"item_code": item_code, "material_source": source})
		for row in self.items:
			row.stock_uom = frappe.get_cached_value("Item", row.item_code, "stock_uom")
			if previous:
				before = opening.get(row.item_code)
				row.opening_qty = flt(before.closing_qty) if before else 0
				row.opening_value = flt(before.closing_value) if before else 0
				row.opening_source = previous.name
			else:
				row.opening_source = _("Entered opening balance") if flt(row.opening_qty) else None
			if row.item_code in output:
				row.production_qty, row.production_qty_source = output[row.item_code], "Cost file"
			elif row.production_qty_source not in (MANUAL, FROM_ITEMS_SHEET):
				row.production_qty = costing.required_production(sold.get(row.item_code, 0), row.opening_qty, row.target_closing_qty)
				row.production_qty_source = "Sales + target closing - opening"
		return opening

	def split_expenses(self, sales, precision, calculated):
		"""Write the shares of every expense that has an automatic basis, reusing the rows in `calculated`."""
		taken, added = {row.share_id for row in self.shares}, []
		for total in self.totals:
			total.exception = None
			if not allocation.is_automatic(total):
				continue
			try:
				shares = allocation.shares_of(total, self.items, sales, self.company, precision)
				repeated = sorted(share.share_id for share in shares if share.share_id in taken)
				if repeated:
					raise allocation.Incomplete(_("These share ids are already used by another expense: {0}. Change the line id.").format(", ".join(repeated)))
			except allocation.Incomplete as reason:
				total.exception = str(reason)
				continue
			taken.update(share.share_id for share in shares)
			added.extend(shares)
		for share in added:
			row = calculated.get(share.share_id)
			if row:
				row.update(share)
				self.append("shares", row)
			else:
				self.append("shares", dict(share))
		self.set_shares(list(self.shares))
		self.warn_of_old_hours()
		return added

	def warn_of_old_hours(self):
		"""Hours are typed for a quantity. When production moves and they do not, someone should look again."""
		old = self.get_doc_before_save()
		fields = {allocation.HOURS[row.allocation_basis] for row in self.totals if row.allocation_basis in allocation.HOURS}
		if not old or not fields:
			return
		before = {row.item_code: row for row in old.items}
		stale = sorted(
			row.item_code for row in self.items
			if row.item_code in before and not row.exclude_from_allocation
			and flt(row.production_qty, 6) != flt(before[row.item_code].production_qty, 6)
			and any(flt(row.get(field)) and flt(row.get(field), 6) == flt(before[row.item_code].get(field), 6) for field in fields)
		)
		if stale:
			frappe.msgprint(
				_("Production changed and the hours did not. Review the hours of: {0}").format(", ".join(stale)), indicator="orange", alert=True
			)

	def cost_items(self, totals, shares, sales, precision, opening):
		by_line = {total.line_id: total for total in totals}
		conversion = {}
		for share in shares:
			total = by_line[share.source_line_id]
			if total.treatment == "ELIGIBLE_CONVERSION":
				by_type = conversion.setdefault(share.item_code, {})
				by_type[total.cost_type] = by_type.get(total.cost_type, 0) + flt(share.amount)
		sold = sold_quantities(sales)
		raw_groups, packing = material_groups(self.company)
		ungrouped = set()
		boms = PlanBOMs(self.company)
		prices = self.material_prices(boms)
		for row in self.items:
			before = opening.get(row.item_code)
			components = {key: value.get("closing") for key, value in json.loads(before.components or "{}").items()} if before else None
			found = problem = None
			if row.material_source in ("BOM", "Price List"):
				from_list = row.material_source == "Price List"
				if from_list and not self.material_price_list:
					problem = _("Choose a material price list on the plan, or change the material cost source.")
				else:
					found = costing.bom_unit_costs(boms.materials(row.item_code), packing, prices if from_list else None)
					if not found:
						problem = _("No active BOM ticked for plan cost and no active default BOM for this item.")
					elif found.unpriced:
						problem = _("No price in {0} on {1} for: {2}").format(
							self.material_price_list, frappe.format(self.price_date, {"fieldtype": "Date"}), ", ".join(found.unpriced)
						)
				if found and raw_groups:
					ungrouped.update(code for code, group in found.materials.items() if group not in raw_groups | packing)
				# A partly priced item would look cheaper than it is, so it shows no material cost at all.
				usable = found and not problem
				row.bom = found.bom if found else None
				row.raw_unit_cost = found.raw_unit_cost if usable else 0
				row.pack_unit_cost = found.pack_unit_cost if usable else 0
			else:
				row.bom = None
			costing.cost_item(row, conversion.get(row.item_code, {}), sold.get(row.item_code, 0), components, precision)
			if problem:
				row.exception = "\n".join(filter(None, [row.exception, problem]))
		warn_repeated(boms.repeated)
		if ungrouped:
			frappe.msgprint(
				_("Materials outside the raw materials and packing groups of {0}, counted as raw materials: {1}")
				.format(self.company, ", ".join(sorted(ungrouped))), indicator="orange", alert=True,
			)

	def material_prices(self, boms):
		"""Prices of every material used by the items priced from the plan's price list."""
		if not self.material_price_list:
			self.price_date = None
			return {}
		self.price_date = self.price_date or self.period_start
		codes = set()
		for row in self.items:
			materials = boms.materials(row.item_code) if row.material_source == "Price List" else None
			if materials:
				codes.update(line.item_code for line in materials.rows)
		return material_prices.price_list_rates(self.material_price_list, codes, self.price_date, self.currency)

	def previous_plan(self):
		name = frappe.db.get_value(
			DOCTYPE, {"company": self.company, "period_end": add_days(self.period_start, -1), "plan_status": "Active", "docstatus": 1}
		)
		return frappe.get_doc(DOCTYPE, name) if name else None

	# ---- file
	@frappe.whitelist()
	def import_file(self):
		"""Replace the totals and shares with the attached file. One problem imports nothing."""
		self.check_permission("write")
		if self.docstatus != 0:
			frappe.throw(_("Only a draft cost plan can be imported into."))
		if not self.file:
			frappe.throw(_("Attach the cost file first."))
		file = frappe.get_doc("File", {"file_url": self.file})
		file.check_permission("read")
		return self.load_tables(*cost_file.read_workbook(file.get_content()))

	def load_tables(self, totals_table, shares_table, items_table=None):
		problems = cost_file.Problems()
		total_rows = cost_file.to_rows(totals_table, cost_file.TOTAL_COLUMNS, ("line_id", "account", "original_cost_center", "cost_type", "treatment", "monthly_amount"), "Totals", problems)
		share_rows, item_rows = [], []
		# Without a Shares sheet, an expense that is not split by the system is reported as short of its shares.
		if cost_file.has_rows(shares_table) or not any(allocation.is_automatic(row) for row in total_rows):
			share_rows = cost_file.to_rows(shares_table, cost_file.SHARE_COLUMNS, ("share_id", "source_line_id", "item_code", "amount"), "Shares", problems)
		if cost_file.has_rows(items_table):
			item_rows = cost_file.to_rows(items_table, cost_file.ITEM_COLUMNS, ("item_code",), "Items", problems)
		precision = currency_precision(frappe.get_cached_value("Company", self.company, "default_currency"))
		sales = approved_sales(self.company, self.fiscal_year, self.budget_month)
		totals, shares = cost_file.check(self.company, total_rows, share_rows, sales, precision, problems)
		items = cost_file.check_items(item_rows, shares, problems)
		if problems:
			frappe.throw(problems.text(), title=_("The cost file has {0} problems. Nothing was imported.").format(len(problems)))
		digest = cost_file.content_hash(totals, shares)
		same_tables = digest == self.file_hash and len(self.totals) == len(totals) and len([row for row in self.shares if not row.is_calculated]) == len(shares)
		unchanged = not self.load_items(items) and same_tables
		if not same_tables:
			self.set("totals", [])
			self.set("shares", [])
			for total in totals:
				self.append("totals", {key: value for key, value in total.items() if key != "row_no"})
			for share in shares:
				self.append("shares", share)
		self.save()
		return {"unchanged": unchanged, "totals": len(totals), "shares": len(shares)}

	def load_items(self, items):
		"""Put the hours and production of the Items sheet on the item rows. Returns whether anything changed."""
		changed, rows = False, {row.item_code: row for row in self.items}
		for row in self.items:
			if row.production_qty_source == FROM_ITEMS_SHEET and "production_qty" not in items.get(row.item_code, {}):
				row.production_qty_source, changed = None, True
		for item_code, values in items.items():
			row = rows.get(item_code)
			if not row:
				source = "Price List" if self.material_price_list else "Manual"
				row, changed = self.append("items", {"item_code": item_code, "material_source": source}), True
			if "production_qty" in values:
				values = {**values, "production_qty_source": FROM_ITEMS_SHEET}
			for field, value in values.items():
				if row.get(field) != value:
					row.set(field, value)
					changed = True
		return changed

	# ---- approval
	def check_reviewed_shares(self):
		"""The approver signs the shares on the saved draft, not shares worked out during the approval."""
		saved = self.get_doc_before_save()
		if saved and calculated_amounts(saved) != calculated_amounts(self):
			frappe.throw(_("The shares split by the system changed since the draft was saved. Save the draft, review the shares, then approve."))

	def before_submit(self):
		self.check_reviewed_shares()
		mass_balance.check_cost_plan(self)
		frappe.db.sql("select name from `tabCompany` where name=%s for update", self.company)
		if not self.totals and not any(flt(row.cogs) for row in self.items):
			frappe.throw(_("The cost plan is empty."))
		if self.issues_count:
			frappe.throw(_("Resolve the {0} exceptions on the totals and items before approval.").format(self.issues_count))
		for row in self.items:
			if row.material_source == "Manual" and flt(row.production_qty) and not (row.material_reason or "").strip():
				frappe.throw(_("Item {0}: a manual material cost needs its source or reason.").format(row.item_code))
		if frappe.session.user == self.prepared_by and not cint(get_settings().allow_cost_plan_self_approval):
			frappe.throw(_("The cost plan must be approved by someone other than its preparer."))
		same_month = {"company": self.company, "fiscal_year": self.fiscal_year, "budget_month": self.budget_month}
		active = frappe.db.get_value(DOCTYPE, {**same_month, "plan_status": "Active", "name": ["!=", self.name]})
		if active:
			if active != self.supersedes:
				frappe.throw(_("Cost plan {0} is active for this month. Create a revision from it.").format(active))
			frappe.db.set_value(DOCTYPE, active, {"plan_status": "Superseded", "superseded_by": self.name}, update_modified=False)
		self.plan_status = "Active"
		self.approved_by, self.approved_on = frappe.session.user, now_datetime()

	def on_cancel(self):
		frappe.throw(_("An approved cost plan is replaced by a revision, not cancelled."))

	def on_trash(self):
		if self.docstatus or self.plan_status != "Draft":
			frappe.throw(_("Approved cost plans are kept as history."))


def calculated_amounts(plan):
	return {row.share_id: flt(row.amount, 6) for row in plan.shares if row.is_calculated}


@frappe.whitelist()
def create_revision(name, reason):
	"""A new draft that carries the active plan's content and will replace it on approval."""
	old = frappe.get_doc(DOCTYPE, name)
	old.check_permission("read")
	frappe.has_permission(DOCTYPE, "create", throw=True)
	if old.plan_status != "Active" or old.docstatus != 1:
		frappe.throw(_("Only the active cost plan can be revised."))
	new = frappe.copy_doc(old)
	new.update({"supersedes": old.name, "revision_reason": reason, "plan_status": "Draft", "prepared_by": frappe.session.user, "approved_by": None, "approved_on": None, "superseded_by": None})
	new.docstatus = 0
	for row in new.get_all_children():
		row.docstatus = 0
	new.insert()
	return new.name


@frappe.whitelist()
def download_template():
	"""An empty workbook with the Totals, Shares and Items sheets and their accepted columns."""
	from io import BytesIO

	from openpyxl import Workbook
	from openpyxl.utils import get_column_letter
	from openpyxl.worksheet.datavalidation import DataValidation

	frappe.has_permission(DOCTYPE, "read", throw=True)
	book = Workbook()
	book.active.title = "Totals"
	book.active.append(list(cost_file.TOTAL_COLUMNS))
	bases = DataValidation(type="list", formula1='"{}"'.format(",".join(allocation.BASES.values())), allow_blank=True)
	column = get_column_letter(cost_file.TOTAL_COLUMNS.index("allocation_basis") + 1)
	bases.add(f"{column}2:{column}1000")
	book.active.add_data_validation(bases)
	book.create_sheet("Shares").append(list(cost_file.SHARE_COLUMNS))
	book.create_sheet("Items").append(list(cost_file.ITEM_COLUMNS))
	out = BytesIO()
	book.save(out)
	frappe.response["filename"] = "item_cost_plan_template.xlsx"
	frappe.response["filecontent"] = out.getvalue()
	frappe.response["type"] = "binary"
