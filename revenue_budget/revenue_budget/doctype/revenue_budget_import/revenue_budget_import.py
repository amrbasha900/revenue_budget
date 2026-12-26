import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt, now_datetime

from revenue_budget import sales_import
from revenue_budget.budget_utils import period_dates

BUDGET = "Customer Revenue Budget"
INPUTS = (
	"company", "fiscal_year", "budget_month", "source_type", "file", "source_fiscal_year", "source_month",
	"qty_change_percent", "rate_change_percent",
)


class RevenueBudgetImport(Document):
	"""Bring a month's sales plan in as draft budgets, from a file or from an earlier month.

	Preview writes nothing. Apply creates or refreshes one draft per customer, all or nothing.
	Approved budgets are never touched: those change through a change request.
	"""

	def validate(self):
		old = self.get_doc_before_save()
		if old and old.status == "Applied":
			frappe.throw(_("An applied import cannot be changed."))
		period_dates(self.fiscal_year, self.budget_month)
		if self.source_type == "Previous Month":
			if not (self.source_fiscal_year and self.source_month):
				frappe.throw(_("Choose the month to copy from."))
			if (self.source_fiscal_year, self.source_month) == (self.fiscal_year, self.budget_month):
				frappe.throw(_("The source month and the target month are the same."))
			for field in ("qty_change_percent", "rate_change_percent"):
				if flt(self.get(field)) <= -100:
					frappe.throw(_("A change of -100% or less would remove the value."))
		elif not self.file:
			frappe.throw(_("Attach the Excel or CSV file."))
		if not old or self.signature() != old.signature():
			self.status = "Draft"
			self.content_hash = None
			self.set("errors", [])
			self.set("budgets", [])
			for field in ("rows_count", "customers_count", "errors_count", "skipped_count", "total_qty", "total_gross", "total_net"):
				self.set(field, 0)

	def signature(self):
		return [self.get(field) or None for field in INPUTS]

	def on_trash(self):
		if self.status == "Applied":
			frappe.throw(_("An applied import is kept as a record and cannot be deleted."))

	# ---- reading
	def read_groups(self):
		problems = sales_import.Problems()
		skipped = 0
		if not frappe.has_permission(BUDGET, "create"):
			frappe.throw(_("You are not allowed to create customer budgets."), frappe.PermissionError)
		if self.source_type == "Previous Month":
			groups, skipped = sales_import.groups_from_month(
				self, self.source_fiscal_year, self.source_month, self.qty_change_percent, self.rate_change_percent, problems
			)
		else:
			file = frappe.get_doc("File", {"file_url": self.file})
			file.check_permission("read")
			table = sales_import.read_table(file.get_content(), file.file_name or self.file)
			rows = sales_import.rows_from_table(table, problems)
			lines = sales_import.normalize(rows, self, problems)
			groups = sales_import.group_by_customer(lines, self, problems)
		for group in groups:
			self.plan_group(group, problems)
		digest = sales_import.content_hash(self, groups)
		earlier = self.applied_twin(digest)
		if earlier:
			problems.add(0, "", earlier, _("The same content was already imported for this month in {0}.").format(earlier))
		return groups, problems, skipped, digest

	def plan_group(self, group, problems):
		"""Decide what happens to this customer's budget, and build it in memory to get its totals."""
		existing = frappe.get_all(
			BUDGET,
			filters={
				"company": self.company, "customer": group.customer, "fiscal_year": self.fiscal_year,
				"budget_month": self.budget_month, "budget_status": ["in", ("Draft", "Active")],
			},
			fields=["name", "budget_status", "total_net_revenue_base"],
		)
		row_no = group.lines[0].row_no
		group.action, group.budget, group.old_net_base = "Created", None, 0
		for budget in existing:
			if budget.budget_status == "Active":
				problems.add(row_no, "customer", group.customer, _("Customer {0} already has approved budget {1} for this month. Change it with a change request or a bulk update.").format(group.customer, budget.name))
				return
			group.action, group.budget, group.old_net_base = "Updated", budget.name, flt(budget.total_net_revenue_base)
		doc = self.build(group)
		if not doc.has_permission("write" if group.budget else "create"):
			problems.add(row_no, "customer", group.customer, _("You are not allowed to plan for customer {0}.").format(group.customer))
			return
		try:
			doc.flags.ignore_links = False
			doc.set_period()
			doc.validate_category()
			doc.calculate()
			doc.validate_sales_row_ids()
		except frappe.ValidationError as error:
			frappe.clear_last_message()
			problems.add(row_no, "customer", group.customer, str(error))
			return
		group.doc = doc

	def build(self, group):
		if group.budget:
			doc = frappe.get_doc(BUDGET, group.budget)
			kept = {row.item_code: row.sales_row_id for row in doc.items}
			doc.set("items", [])
		else:
			doc = frappe.new_doc(BUDGET)
			kept = {}
			doc.update(
				{"company": self.company, "customer": group.customer, "fiscal_year": self.fiscal_year, "budget_month": self.budget_month}
			)
		doc.update(
			{
				"customer_category": group.customer_category, "is_export": group.is_export,
				"currency": group.currency, "exchange_rate": group.exchange_rate, "import_batch": self.name,
			}
		)
		for line in group.lines:
			doc.append(
				"items",
				{
					"item_code": line.item_code, "planned_qty": line.planned_qty, "planned_rate": line.planned_rate,
					"discount_mode": line.discount_mode, "discount_unit_amount": line.discount_unit_amount,
					"planned_discount_percentage": line.planned_discount_percentage,
					"planned_return_quantity": line.planned_return_quantity,
					# The file's own row id is the line identity, so cost shares can point at it. Without
					# one, a line that stays in a refreshed draft keeps the identity it had.
					"sales_row_id": line.source_row_id or kept.get(line.item_code),
					"source_uom": line.source_uom, "source_qty": line.source_qty, "conversion_factor": line.conversion_factor,
				},
			)
		return doc

	def applied_twin(self, digest):
		for name in frappe.get_all(
			self.doctype, filters={"content_hash": digest, "status": "Applied", "name": ["!=", self.name]}, pluck="name"
		):
			budgets = frappe.get_all("Revenue Budget Import Budget", filters={"parent": name}, pluck="budget")
			# Re-importing is allowed only when every budget of the earlier import was deleted.
			if frappe.get_all(BUDGET, filters={"name": ["in", budgets or [""]], "docstatus": ["<", 2]}, limit=1):
				return name
		return None

	def store(self, groups, problems, skipped, digest):
		self.set("errors", [])
		self.set("budgets", [])
		for problem in sorted(problems, key=lambda problem: problem.row_no)[:500]:
			self.append("errors", problem)
		self.rows_count = sum(len(group.lines) for group in groups)
		self.customers_count, self.errors_count, self.skipped_count = len(groups), len(problems), skipped
		self.total_qty = self.total_gross = self.total_net = 0
		for group in groups:
			doc = group.get("doc")
			if doc:
				rate = flt(doc.exchange_rate)
				self.total_qty += flt(doc.total_qty)
				self.total_gross += flt(doc.total_gross_revenue) * rate
				self.total_net += flt(doc.total_net_revenue_base)
			self.append(
				"budgets",
				{
					"customer": group.customer, "budget": group.budget, "action": group.action if doc else "",
					"lines_count": len(group.lines), "old_net_base": group.old_net_base,
					"net_base": flt(doc.total_net_revenue_base) if doc else 0,
				},
			)
		self.content_hash = digest

	# ---- actions
	@frappe.whitelist()
	def preview(self):
		self.check_permission("write")
		if self.status == "Applied":
			frappe.throw(_("This import is already applied."))
		groups, problems, skipped, digest = self.read_groups()
		self.store(groups, problems, skipped, digest)
		self.status = "Previewed"
		self.save()
		return self.as_dict()

	@frappe.whitelist()
	def apply(self):
		self.check_permission("write")
		status = frappe.db.get_value(self.doctype, self.name, "status", for_update=True)
		if status == "Applied":
			frappe.throw(_("This import is already applied."))
		if status != "Previewed" or not self.content_hash:
			frappe.throw(_("Preview the import before applying it."))
		previewed = (self.content_hash, [(row.customer, row.budget, row.action, flt(row.old_net_base)) for row in self.budgets])
		groups, problems, skipped, digest = self.read_groups()
		if problems:
			frappe.throw(_("The import now has {0} problems. Preview again to see them. Nothing was applied.").format(len(problems)))
		now = (digest, [(group.customer, group.budget, group.action, flt(group.old_net_base)) for group in groups])
		if now != previewed:
			frappe.throw(_("The source or the budgets changed since the preview. Preview again before applying."))
		if not groups:
			frappe.throw(_("Nothing to import."))
		self.store(groups, problems, skipped, digest)
		# One transaction: a failure on any customer rolls back every budget of this import.
		for group, result in zip(groups, self.budgets):
			doc = self.build(group)
			doc.save() if group.budget else doc.insert()
			result.budget, result.net_base = doc.name, doc.total_net_revenue_base
		self.total_net = sum(flt(row.net_base) for row in self.budgets)
		self.status = "Applied"
		self.applied_by, self.applied_on = frappe.session.user, now_datetime()
		self.save()
		return self.as_dict()


@frappe.whitelist()
def download_template():
	"""An empty sheet with the accepted columns, in the order of the agreed template."""
	from frappe.utils.xlsxutils import make_xlsx

	frappe.has_permission("Revenue Budget Import", "read", throw=True)
	frappe.response["filename"] = "revenue_budget_sales_template.xlsx"
	frappe.response["filecontent"] = make_xlsx([list(sales_import.COLUMNS)], "Sales Plan").getvalue()
	frappe.response["type"] = "binary"
