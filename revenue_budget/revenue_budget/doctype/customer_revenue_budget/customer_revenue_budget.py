import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, flt

from revenue_budget.budget_utils import (
	channel_of,
	currency_precision,
	last_is_export,
	lock_series,
	money,
	new_sales_row_id,
	period_dates,
	item_defaults,
	series_key,
)
from revenue_budget.sales_approval import check_submission

ITEM_INFO = ["item_name", "item_group", "brand", "stock_uom"]


class CustomerRevenueBudget(Document):
	def autoname(self):
		# The series guard owns the name and the revision number. It is locked here, so two
		# sessions creating the first budget of a customer month wait for each other.
		if not self.company or not self.customer or not self.fiscal_year or not self.budget_month:
			frappe.throw(_("Company, customer, fiscal year and month are required for naming."))
		self.set_period()
		series = lock_series(self.company, self.customer, self.fiscal_year, self.budget_month)
		if not self.flags.revision_application:
			draft = frappe.db.get_value(
				"Customer Revenue Budget", {"series_key": self.series_key, "docstatus": 0}, "name"
			)
			if draft:
				frappe.throw(_("Draft budget {0} already exists for this customer and month.").format(draft))
		self.series = series.name
		self.revision_no = cint(series.last_revision_no) + 1
		frappe.db.set_value(
			"Revenue Budget Series", series.name, "last_revision_no", self.revision_no, update_modified=False
		)
		self.name = f"{series.name}-V{self.revision_no}"

	def set_period(self):
		self.period_start, self.period_end = period_dates(self.fiscal_year, self.budget_month)
		self.series_key = series_key(self.company, self.customer, self.fiscal_year, self.budget_month)

	def validate(self):
		if not self.is_new():
			old = self.get_doc_before_save()
			if old and old.docstatus == 1:
				frappe.throw(_("Submitted budgets are immutable. Use a change request."))
		if self.budget_status != "Draft":
			frappe.throw(_("Budget status is managed by the system."))
		if flt(self.exchange_rate) <= 0:
			frappe.throw(_("Exchange rate must be positive."))
		if not self.items:
			frappe.throw(_("At least one budget item is required."))
		self.set_period()
		self.validate_category()
		self.set_customer_snapshot()
		self.calculate()
		self.validate_sales_row_ids()
		existing = frappe.get_all(
			"Customer Revenue Budget",
			filters={"series_key": self.series_key, "budget_status": "Active", "name": ["!=", self.name or ""]},
			pluck="name",
			limit=1,
		)
		if existing and not self.flags.revision_application:
			frappe.throw(_("An active budget exists for the same company, customer, year and month."))

	def validate_category(self):
		if not self.customer_category:
			return
		category_company = frappe.db.get_value("Revenue Budget Customer Category", self.customer_category, "company")
		if category_company and category_company != self.company:
			frappe.throw(
				_("Customer category {0} belongs to company {1}, not {2}.").format(
					self.customer_category, category_company, self.company
				)
			)

	def set_customer_snapshot(self):
		self.is_export = cint(self.is_export)
		self.sales_channel = channel_of(self.is_export)
		if self.flags.revision_application:
			# A revision keeps the snapshot of the budget it replaces.
			return
		customer = frappe.db.get_value("Customer", self.customer, ["customer_group", "territory"], as_dict=True)
		if customer:
			self.customer_group, self.territory = customer.customer_group, customer.territory

	def calculate(self):
		precision = currency_precision(self.currency)
		base_precision = currency_precision(frappe.get_cached_value("Company", self.company, "default_currency"))
		rate = flt(self.exchange_rate)
		seen = set()
		totals = dict.fromkeys(
			("gross", "discount", "net", "net_base", "qty", "returns", "commercial", "final", "final_base"), 0.0
		)
		for row in self.items:
			if row.item_code in seen:
				frappe.throw(_("Duplicate item: {0}").format(row.item_code))
			seen.add(row.item_code)
			if flt(row.planned_qty) < 0 or flt(row.planned_rate) < 0:
				frappe.throw(_("Quantity and price cannot be negative."))
			if flt(row.planned_return_quantity) < 0:
				frappe.throw(_("Return quantity cannot be negative."))
			if flt(row.planned_return_quantity) > flt(row.planned_qty):
				frappe.throw(
					_("Row {0}: return quantity {1} exceeds planned quantity {2} for item {3}.").format(
						row.idx, flt(row.planned_return_quantity), flt(row.planned_qty), row.item_code
					)
				)
			self.set_item_snapshot(row)

			row.planned_gross_revenue = money(flt(row.planned_qty) * flt(row.planned_rate), precision)
			if row.discount_mode == "Unit Amount":
				unit = flt(row.discount_unit_amount)
				if unit < 0 or unit > flt(row.planned_rate):
					frappe.throw(_("Row {0}: discount per unit must be between zero and the price.").format(row.idx))
				row.planned_discount_amount = money(flt(row.planned_qty) * unit, precision)
				# The amount is the source of truth; the percentage is for display only.
				row.planned_discount_percentage = unit / flt(row.planned_rate) * 100 if flt(row.planned_rate) else 0
			else:
				row.discount_mode = "Percent"
				row.discount_unit_amount = 0
				if not 0 <= flt(row.planned_discount_percentage) <= 100:
					frappe.throw(_("Invalid discount percentage."))
				row.planned_discount_amount = money(
					row.planned_gross_revenue * flt(row.planned_discount_percentage) / 100, precision
				)
			# Historical meaning kept: net of the line discount, before returns and agreement discount.
			row.planned_net_revenue = money(row.planned_gross_revenue - row.planned_discount_amount, precision)
			row.planned_net_revenue_base = money(row.planned_net_revenue * rate, base_precision)

			net_unit_price = row.planned_net_revenue / flt(row.planned_qty) if flt(row.planned_qty) else 0
			row.planned_return_amount = money(flt(row.planned_return_quantity) * net_unit_price, precision)
			row.commercial_discount_amount = money(row.commercial_discount_amount, precision)
			row.planned_final_net_revenue = money(
				row.planned_net_revenue - row.planned_return_amount - row.commercial_discount_amount, precision
			)
			row.planned_final_net_revenue_base = money(row.planned_final_net_revenue * rate, base_precision)

			totals["gross"] += row.planned_gross_revenue
			totals["discount"] += row.planned_discount_amount
			totals["net"] += row.planned_net_revenue
			totals["net_base"] += row.planned_net_revenue_base
			totals["qty"] += flt(row.planned_qty)
			totals["returns"] += row.planned_return_amount
			totals["commercial"] += row.commercial_discount_amount
			totals["final"] += row.planned_final_net_revenue
			totals["final_base"] += row.planned_final_net_revenue_base

		self.total_gross_revenue = money(totals["gross"], precision)
		self.total_discount_amount = money(totals["discount"], precision)
		self.total_net_revenue = money(totals["net"], precision)
		self.total_net_revenue_base = money(totals["net_base"], base_precision)
		self.total_qty = totals["qty"]
		self.total_return_amount = money(totals["returns"], precision)
		self.total_commercial_discount = money(totals["commercial"], precision)
		self.total_final_net_revenue = money(totals["final"], precision)
		self.total_final_net_revenue_base = money(totals["final_base"], base_precision)

	def set_item_snapshot(self, row):
		# Approved dimensions are a snapshot: a revision keeps them for lines it did not replace.
		if self.flags.revision_application and row.item_name:
			return
		item = frappe.db.get_value("Item", row.item_code, ITEM_INFO, as_dict=True)
		if not item:
			frappe.throw(_("Item not found: {0}").format(row.item_code))
		row.item_name, row.item_group, row.brand, row.uom = item.item_name, item.item_group, item.brand, item.stock_uom
		defaults = item_defaults(row.item_code, self.company, item.item_group, item.brand)
		row.product_cost_center, row.income_account = defaults.cost_center, defaults.income_account

	def validate_sales_row_ids(self):
		seen = set()
		for row in self.items:
			if not row.sales_row_id:
				row.sales_row_id = new_sales_row_id()
			if row.sales_row_id in seen:
				frappe.throw(_("Duplicate sales row id: {0}").format(row.sales_row_id))
			seen.add(row.sales_row_id)
		clash = frappe.db.sql(
			"""select i.sales_row_id, b.name from `tabRevenue Budget Item` i
			join `tabCustomer Revenue Budget` b on b.name = i.parent
			where i.sales_row_id in %(ids)s and b.company = %(company)s
			and b.fiscal_year = %(fiscal_year)s and b.budget_month = %(month)s
			and b.series_key != %(series_key)s and b.budget_status in ('Draft', 'Active') limit 1""",
			{
				"ids": tuple(seen),
				"company": self.company,
				"fiscal_year": self.fiscal_year,
				"month": self.budget_month,
				"series_key": self.series_key,
			},
		)
		if clash:
			frappe.throw(_("Sales row id {0} is already used by budget {1}.").format(clash[0][0], clash[0][1]))

	def before_submit(self):
		if self.budget_status != "Draft":
			frappe.throw(_("Only draft budgets can be submitted."))
		check_submission(self)
		series = lock_series(self.company, self.customer, self.fiscal_year, self.budget_month)
		replacing = self.flags.revision_application and series.active_budget == self.supersedes
		if series.active_budget and series.active_budget != self.name and not replacing:
			frappe.throw(_("An active budget already exists for this period."))
		if not self.flags.revision_application and frappe.db.exists(
			"Customer Revenue Budget", {"series_key": self.series_key, "budget_status": "Active"}
		):
			frappe.throw(_("An active budget already exists for this period."))
		self.series = series.name
		self.budget_status = "Active"
		frappe.db.set_value("Revenue Budget Series", series.name, "active_budget", self.name, update_modified=False)

	def on_submit(self):
		# A tier is earned on the whole year, so a newly approved month can change the agreement
		# discount of the other months: recalculate the customer's year.
		if self.flags.revision_application:
			return  # the change request recalculates after the old revision is superseded
		from revenue_budget.commercial_forecast import sync_line_discounts

		sync_line_discounts(self.company, self.customer, self.fiscal_year)

	def on_cancel(self):
		frappe.throw(_("Use a budget cancellation request, not direct cancellation."))

	def on_trash(self):
		if self.docstatus or self.budget_status != "Draft":
			frappe.throw(_("Historical budgets cannot be deleted."))


@frappe.whitelist()
def default_is_export(company, customer):
	"""Is Export of the customer's latest budget, used to prefill a new budget."""
	if not frappe.has_permission("Customer Revenue Budget", "read"):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	value = last_is_export(company, customer)
	return {"found": value is not None, "is_export": cint(value)}
