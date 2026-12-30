import hashlib
import json
from decimal import ROUND_HALF_UP, Decimal

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, flt, now_datetime
from frappe.utils.nestedset import get_descendants_of

from revenue_budget.budget_utils import currency_precision, get_settings, money
from revenue_budget.sales_approval import require_reviewer, submit_generated

BUDGET = "Customer Revenue Budget"
INPUTS = (
	"company", "fiscal_year", "budget_month", "customer_scope", "customer_category", "sales_channel",
	"item_scope", "item_group", "brand", "qty_change_percent", "rate_change_percent",
)


class RevenueBudgetBulkUpdate(Document):
	"""Raise or lower the quantities and prices of one month by a percentage.

	Draft budgets are edited in place. Approved budgets get a change request each, so every change
	is a new revision and the old one stays on record. One failure applies nothing.
	"""

	def validate(self):
		old = self.get_doc_before_save()
		if old and old.status == "Applied":
			frappe.throw(_("An applied bulk update cannot be changed."))
		if not flt(self.qty_change_percent) and not flt(self.rate_change_percent):
			frappe.throw(_("Enter a quantity change, a price change, or both."))
		for field in ("qty_change_percent", "rate_change_percent"):
			if flt(self.get(field)) <= -100:
				frappe.throw(_("A change of -100% or less would remove the value."))
		if self.customer_scope == "Selected Customers" and not self.customers:
			frappe.throw(_("Select at least one customer."))
		if self.customer_scope == "Customer Category" and not self.customer_category:
			frappe.throw(_("Select a customer category."))
		if self.customer_scope == "Sales Channel" and not self.sales_channel:
			frappe.throw(_("Select a sales channel."))
		if self.item_scope == "Selected Items" and not self.items:
			frappe.throw(_("Select at least one item."))
		if self.item_scope == "Item Group" and not self.item_group:
			frappe.throw(_("Select an item group."))
		if self.item_scope == "Brand" and not self.brand:
			frappe.throw(_("Select a brand."))
		if not old or self.scope_signature() != old.scope_signature():
			# Any edit of the scope or the percentages makes the preview stale.
			self.status = "Draft"
			self.preview_hash = None
			self.set("results", [])
			for field in ("budgets_count", "lines_count", "skipped_count", "errors_count"):
				self.set(field, 0)
			for field in ("old_qty", "new_qty", "old_net_base", "new_net_base"):
				self.set(field, 0)

	def scope_signature(self):
		# A second user reopens the preview from the database. Keep 10 and
		# 10.0 equivalent across JSON and database representations.
		return (
			[
				(flt(self.get(field)) if field in ("qty_change_percent", "rate_change_percent") else self.get(field))
				or None
				for field in INPUTS
			],
			sorted(row.customer for row in self.customers),
			sorted(row.item_code for row in self.items),
		)

	def on_trash(self):
		if self.status == "Applied":
			frappe.throw(_("An applied bulk update is kept as a record and cannot be deleted."))

	# ---- scope
	def budget_filters(self):
		filters = {
			"company": self.company,
			"fiscal_year": self.fiscal_year,
			"budget_month": self.budget_month,
			"budget_status": ["in", ("Draft", "Active")],
		}
		if self.customer_scope == "Selected Customers":
			filters["customer"] = ["in", [row.customer for row in self.customers]]
		elif self.customer_scope == "Customer Category":
			filters["customer_category"] = self.customer_category
		elif self.customer_scope == "Sales Channel":
			filters["sales_channel"] = self.sales_channel
		return filters

	def item_matcher(self):
		if self.item_scope == "Selected Items":
			wanted = {row.item_code for row in self.items}
			return lambda row: row.item_code in wanted
		if self.item_scope == "Item Group":
			groups = {self.item_group, *get_descendants_of("Item Group", self.item_group)}
			return lambda row: row.item_group in groups
		if self.item_scope == "Brand":
			return lambda row: row.brand == self.brand
		return lambda row: True

	def budgets_in_scope(self):
		"""Budgets the user may change, and how many matching budgets are outside their permission."""
		filters = self.budget_filters()
		everything = frappe.get_all(BUDGET, filters=filters, pluck="name")
		readable = frappe.get_list(BUDGET, filters=filters, pluck="name", limit_page_length=0, order_by="name asc")
		allowed = []
		for name in readable:
			budget = frappe.get_doc(BUDGET, name)
			needed = "submit" if budget.docstatus == 1 else "write"
			if frappe.has_permission(BUDGET, needed, doc=budget):
				allowed.append(budget)
		return allowed, len(everything) - len(allowed)

	# ---- calculation
	def build_plan(self):
		budgets, skipped = self.budgets_in_scope()
		matches = self.item_matcher()
		whole_units = cint(get_settings().whole_unit_quantities)
		qty_factor = 1 + flt(self.qty_change_percent) / 100
		rate_factor = 1 + flt(self.rate_change_percent) / 100
		plan = []
		for budget in budgets:
			precision = currency_precision(budget.currency)
			changes, errors = [], []
			simulated = frappe.get_doc(budget.as_dict())
			simulated.flags.revision_application = True
			for row, copy in zip(budget.items, simulated.items):
				if not matches(row):
					continue
				new_qty = self.new_quantity(row, qty_factor, whole_units)
				new_rate = money(flt(row.planned_rate) * rate_factor, precision) if flt(self.rate_change_percent) else flt(row.planned_rate)
				if new_qty < flt(row.planned_return_quantity):
					errors.append(
						_("Item {0}: new quantity {1} is below the planned return {2}.").format(
							row.item_code, new_qty, flt(row.planned_return_quantity)
						)
					)
				if row.discount_mode == "Unit Amount" and new_rate < flt(row.discount_unit_amount):
					errors.append(_("Item {0}: new price is below its discount per unit.").format(row.item_code))
				if new_qty == flt(row.planned_qty) and new_rate == flt(row.planned_rate):
					continue
				copy.planned_qty, copy.planned_rate = new_qty, new_rate
				changes.append(
					frappe._dict(
						item_code=row.item_code, sales_row_id=row.sales_row_id,
						old_qty=flt(row.planned_qty), new_qty=new_qty, new_rate=new_rate,
					)
				)
			if not changes and not errors:
				continue
			if not errors:
				simulated.calculate()
			plan.append(
				frappe._dict(
					budget=budget, changes=changes, errors=errors,
					old_net_base=flt(budget.total_net_revenue_base),
					new_net_base=flt(simulated.total_net_revenue_base) if not errors else flt(budget.total_net_revenue_base),
				)
			)
		return plan, skipped

	@staticmethod
	def new_quantity(row, factor, whole_units):
		if factor == 1:
			return flt(row.planned_qty)
		value = Decimal(str(flt(row.planned_qty))) * Decimal(str(factor))
		must_be_whole = whole_units and frappe.get_cached_value("UOM", row.uom, "must_be_whole_number")
		quantum = Decimal(1) if must_be_whole else Decimal("0.001")
		return float(value.quantize(quantum, rounding=ROUND_HALF_UP))

	def plan_hash(self, plan):
		"""Identifies exactly what was previewed: the inputs, each budget's state and each new value."""
		payload = {
			"scope": self.scope_signature(),
			"budgets": [
				[entry.budget.name, str(entry.budget.modified), entry.budget.budget_status,
				 [[c.sales_row_id, c.new_qty, c.new_rate] for c in entry.changes]]
				for entry in plan
			],
		}
		return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()

	def store_plan(self, plan, skipped):
		self.set("results", [])
		totals = dict.fromkeys(("old_qty", "new_qty", "old_net_base", "new_net_base"), 0.0)
		errors = lines = 0
		for entry in plan:
			budget = entry.budget
			errors += len(entry.errors)
			lines += len(entry.changes)
			totals["old_qty"] += sum(c.old_qty for c in entry.changes)
			totals["new_qty"] += sum(c.new_qty for c in entry.changes)
			totals["old_net_base"] += entry.old_net_base
			totals["new_net_base"] += entry.new_net_base
			self.append(
				"results",
				{
					"budget": budget.name,
					"customer": budget.customer,
					"status_before": budget.budget_status,
					"action": "Error" if entry.errors else ("Revision Created" if budget.docstatus == 1 else "Draft Edited"),
					"lines_count": len(entry.changes),
					"old_net_base": entry.old_net_base,
					"new_net_base": entry.new_net_base,
					"message": "\n".join(entry.errors),
				},
			)
		self.budgets_count, self.lines_count = len(plan), lines
		self.skipped_count, self.errors_count = skipped, errors
		self.update(totals)
		self.preview_hash = self.plan_hash(plan)

	# ---- actions
	@frappe.whitelist()
	def preview(self):
		self.check_permission("write")
		if self.status == "Applied":
			frappe.throw(_("This bulk update is already applied."))
		plan, skipped = self.build_plan()
		self.store_plan(plan, skipped)
		self.status = "Previewed"
		self.save()
		return self.as_dict()

	@frappe.whitelist()
	def apply(self):
		self.check_permission("write")
		# The row lock makes a double click or a second session wait, then see "Applied".
		saved = frappe.get_doc(self.doctype, self.name, for_update=True)
		saved.check_permission("write")
		if saved.status == "Applied":
			frappe.throw(_("This bulk update is already applied."))
		if saved.status != "Previewed" or not saved.preview_hash:
			frappe.throw(_("Preview the bulk update before applying it."))
		plan, skipped = self.build_plan()
		if self.plan_hash(plan) != saved.preview_hash or self.reason != saved.reason:
			frappe.throw(_("Budgets changed since the preview. Preview again before applying."))
		if not plan:
			frappe.throw(_("Nothing to change."))
		if any(entry.errors for entry in plan):
			frappe.throw(_("Fix the errors shown in the preview first. Nothing was applied."))

		# Draft edits do not grant approval. A batch that revises even one active
		# budget must be reviewed by a different user before the first write.
		if any(entry.budget.docstatus == 1 for entry in plan):
			require_reviewer(saved)
		self.store_plan(plan, skipped)
		# Everything below runs in this request's transaction: one failure rolls all of it back.
		for entry, result in zip(plan, self.results):
			if entry.budget.docstatus == 1:
				request = self.revise(entry)
				result.change_request, result.result_budget = request.name, request.result_budget
				result.new_net_base = frappe.db.get_value(BUDGET, request.result_budget, "total_net_revenue_base")
			else:
				self.edit_draft(entry)
				result.new_net_base = frappe.db.get_value(BUDGET, entry.budget.name, "total_net_revenue_base")
		self.new_net_base = sum(flt(row.new_net_base) for row in self.results)
		self.status = "Applied"
		self.applied_by, self.applied_on = frappe.session.user, now_datetime()
		self.save()
		return self.as_dict()

	def change_type(self):
		if flt(self.qty_change_percent) and flt(self.rate_change_percent):
			return "Price and Quantity Change"
		return "Quantity Change" if flt(self.qty_change_percent) else "Price Change"

	def revise(self, entry):
		kind = self.change_type()
		request = frappe.new_doc("Revenue Budget Change Request")
		request.update(
			{"budget": entry.budget.name, "change_type": kind, "reason": self.reason, "bulk_update": self.name}
		)
		for change in entry.changes:
			detail = {"item_code": change.item_code}
			if kind != "Price Change":
				detail["new_qty"] = change.new_qty
			if kind != "Quantity Change":
				detail["new_rate"] = change.new_rate
			request.append("details", detail)
		submit_generated(request)
		return request

	def edit_draft(self, entry):
		budget = entry.budget
		by_id = {row.sales_row_id: row for row in budget.items}
		for change in entry.changes:
			row = by_id[change.sales_row_id]
			row.planned_qty, row.planned_rate = change.new_qty, change.new_rate
		budget.save()
