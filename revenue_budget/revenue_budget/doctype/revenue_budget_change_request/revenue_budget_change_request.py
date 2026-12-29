import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt

from revenue_budget.budget_utils import lock_series
from revenue_budget.sales_approval import check_submission, submit_generated

# Fields each change type must fill, and those it may fill.
FIELDS = {
	"Price Change": {"new_rate"},
	"Quantity Change": {"new_qty"},
	"Price and Quantity Change": {"new_qty", "new_rate"},
	"Discount Change": {"new_discount_percentage"},
	"Return Quantity Change": {"new_return_quantity"},
	"Add Item": {"new_item_code", "new_qty", "new_rate", "new_discount_percentage"},
	"Remove Item": set(),
	"Replace Item": {"new_item_code", "new_qty", "new_rate", "new_discount_percentage"},
}
OPTIONAL = {
	"Discount Change": {"new_discount_unit_amount"},
	"Add Item": {"new_discount_unit_amount", "new_return_quantity"},
	"Replace Item": {"new_discount_unit_amount", "new_return_quantity"},
}
ALL_NEW = (
	"new_item_code", "new_qty", "new_rate", "new_discount_percentage",
	"new_discount_unit_amount", "new_return_quantity",
)
HEAD_ONLY = ("Exchange Rate Change", "Cancel Budget")

# Every business field is copied explicitly, zero values included, so a revision never drops data.
HEAD_FIELDS = (
	"company", "customer", "customer_category", "is_export", "sales_channel", "customer_group", "territory",
	"fiscal_year", "budget_month", "currency", "exchange_rate",
)
ITEM_FIELDS = (
	"item_code", "item_name", "item_group", "brand", "uom", "sales_row_id", "product_cost_center", "income_account",
	"planned_qty", "planned_rate", "discount_mode", "discount_unit_amount", "planned_discount_percentage",
	"planned_return_quantity", "commercial_discount_amount",
)


from revenue_budget.commercial_forecast import sync_line_discounts

class RevenueBudgetChangeRequest(Document):
	def validate(self):
		if not self.is_new():
			old = self.get_doc_before_save()
			if old and old.docstatus == 1:
				frappe.throw(_("Applied requests cannot be changed."))
		if self.request_status != "Draft":
			frappe.throw(_("Request status is system-managed."))
		self.check_request()

	def check_request(self, budget=None):
		budget = budget or frappe.get_doc("Customer Revenue Budget", self.budget)
		budget.check_permission("read")
		if budget.docstatus != 1 or budget.budget_status != "Active":
			frappe.throw(_("Change request must reference an active, submitted budget."))
		kind = self.change_type
		if kind not in FIELDS and kind not in HEAD_ONLY:
			frappe.throw(_("Unsupported change type."))
		if kind in HEAD_ONLY:
			if self.details:
				frappe.throw(_("Item rows are forbidden for this change type."))
			if kind == "Exchange Rate Change" and flt(self.new_exchange_rate) <= 0:
				frappe.throw(_("New exchange rate must be positive."))
			if kind == "Cancel Budget" and flt(self.new_exchange_rate):
				frappe.throw(_("Cancellation must not alter exchange rate."))
			return
		if flt(self.new_exchange_rate):
			frappe.throw(_("Exchange rate changes require their own change type."))
		if not self.details:
			frappe.throw(_("At least one item change is required."))
		current = {r.item_code: r for r in budget.items}
		touched, added = set(), set()
		required, optional = FIELDS[kind], OPTIONAL.get(kind, set())
		for row in self.details:
			if kind == "Add Item":
				if row.item_code:
					frappe.throw(_("Add Item cannot reference an existing line."))
				identity = row.new_item_code
			else:
				if not row.item_code or row.item_code not in current:
					frappe.throw(_("Existing item is required."))
				identity = row.item_code
			if identity in touched:
				frappe.throw(_("Duplicate change row."))
			touched.add(identity)
			for key in ALL_NEW:
				if key not in required and key not in optional and row.get(key) not in (None, "", 0):
					frappe.throw(_("Field {0} is forbidden for {1}.").format(key, kind))
			for key in required:
				if key == "new_discount_percentage" and flt(row.new_discount_unit_amount):
					continue
				if row.get(key) is None or row.get(key) == "":
					frappe.throw(_("Field {0} is required.").format(key))
			for key in ALL_NEW[1:]:
				if flt(row.get(key)) < 0:
					frappe.throw(_("Negative values are forbidden."))
			if flt(row.new_discount_percentage) > 100:
				frappe.throw(_("Discount cannot exceed 100%."))
			if flt(row.new_discount_unit_amount) and flt(row.new_discount_percentage):
				frappe.throw(_("Give the discount as a percentage or as an amount per unit, not both."))
			if kind in ("Add Item", "Replace Item"):
				if not row.new_item_code or row.new_item_code in added or row.new_item_code in current:
					frappe.throw(_("New item must be unique and not already in the budget."))
				added.add(row.new_item_code)
				if flt(row.new_return_quantity) > flt(row.new_qty):
					frappe.throw(_("Return quantity cannot exceed the quantity."))
			old = current.get(row.item_code)
			if old:
				row.sales_row_id = old.sales_row_id
				row.old_qty, row.old_rate = old.planned_qty, old.planned_rate
				row.old_discount_percentage = old.planned_discount_percentage
				row.old_return_quantity = old.planned_return_quantity
				if kind in ("Quantity Change", "Price and Quantity Change") and flt(row.new_qty) < flt(
					old.planned_return_quantity
				):
					frappe.throw(
						_("Item {0}: new quantity {1} is below the planned return {2}.").format(
							row.item_code, flt(row.new_qty), flt(old.planned_return_quantity)
						)
					)
				if kind == "Return Quantity Change" and flt(row.new_return_quantity) > flt(old.planned_qty):
					frappe.throw(_("Item {0}: return quantity cannot exceed the quantity.").format(row.item_code))

	def before_submit(self):
		check_submission(self)
		# Only an independently reviewed request can apply the change.
		# The series guard is locked first; the active revision is then re-read inside the lock, and
		# the replacement, its submission and the links all happen in this one transaction.
		key = frappe.db.get_value(
			"Customer Revenue Budget", self.budget, ["company", "customer", "fiscal_year", "budget_month"]
		)
		if not key:
			frappe.throw(_("Budget {0} was not found.").format(self.budget))
		series = lock_series(*key)
		frappe.db.sql("select name from `tabCustomer Revenue Budget` where name=%s for update", self.budget)
		budget = frappe.get_doc("Customer Revenue Budget", self.budget)
		if budget.budget_status != "Active" or (series.active_budget and series.active_budget != budget.name):
			frappe.throw(_("Budget has already been superseded."))
		budget.check_permission("submit")
		self.check_request(budget)
		if self.change_type == "Cancel Budget":
			frappe.db.set_value(
				"Customer Revenue Budget", budget.name, "budget_status", "Cancelled", update_modified=False
			)
			frappe.db.set_value("Revenue Budget Series", series.name, "active_budget", None, update_modified=False)
			self.impact_net_revenue = -flt(budget.total_net_revenue_base)
			self.request_status = "Applied"
			sync_line_discounts(budget.company, budget.customer, budget.fiscal_year)
			return
		new = self.build_revision(budget)
		# Old version is preserved in full; only new version appears in active reports.
		frappe.db.set_value(
			"Customer Revenue Budget", budget.name, "budget_status", "Superseded", update_modified=False
		)
		new.flags.revision_application = True
		submit_generated(new)
		frappe.db.set_value("Customer Revenue Budget", budget.name, "superseded_by", new.name, update_modified=False)
		self.result_budget = new.name
		# Same net definition on both sides: net of the line discount in company currency.
		self.impact_net_revenue = flt(new.total_net_revenue_base) - flt(budget.total_net_revenue_base)
		self.request_status = "Applied"
		# The year's agreement discount is recalculated once the old revision is out of the way.
		sync_line_discounts(budget.company, budget.customer, budget.fiscal_year)

	def build_revision(self, budget):
		new = frappe.new_doc("Customer Revenue Budget")
		for field in HEAD_FIELDS:
			new.set(field, budget.get(field))
		new.supersedes = budget.name
		for item in budget.items:
			row = {field: item.get(field) for field in ITEM_FIELDS}
			row["previous_row"] = item.name
			new.append("items", row)
		kind = self.change_type
		if kind == "Exchange Rate Change":
			new.exchange_rate = self.new_exchange_rate
			return new
		by_code = {row.item_code: row for row in new.items}
		for change in self.details:
			if kind == "Add Item":
				new.append("items", self.new_line(change))
			elif kind == "Remove Item":
				new.items = [row for row in new.items if row.item_code != change.item_code]
			elif kind == "Replace Item":
				old = by_code[change.item_code]
				position = new.items.index(old)
				new.items = [row for row in new.items if row is not old]
				# The substitute is a new sale line: it gets its own identity and no inherited return.
				new.append("items", dict(self.new_line(change), previous_row=old.previous_row))
				new.items.insert(position, new.items.pop())
			else:
				row = by_code[change.item_code]
				if kind in ("Price Change", "Price and Quantity Change"):
					row.planned_rate = change.new_rate
				if kind in ("Quantity Change", "Price and Quantity Change"):
					row.planned_qty = change.new_qty
				if kind == "Discount Change":
					self.set_discount(row, change)
				if kind == "Return Quantity Change":
					row.planned_return_quantity = change.new_return_quantity
		for index, row in enumerate(new.items, start=1):
			row.idx = index
		return new

	@staticmethod
	def set_discount(row, change):
		if flt(change.new_discount_unit_amount):
			row.discount_mode, row.discount_unit_amount = "Unit Amount", change.new_discount_unit_amount
		else:
			row.discount_mode, row.discount_unit_amount = "Percent", 0
			row.planned_discount_percentage = change.new_discount_percentage

	def new_line(self, change):
		line = frappe._dict(
			item_code=change.new_item_code,
			planned_qty=change.new_qty,
			planned_rate=change.new_rate,
			planned_return_quantity=flt(change.new_return_quantity),
		)
		self.set_discount(line, change)
		return line

	def on_cancel(self):
		frappe.throw(_("Applied requests cannot be cancelled."))
