import frappe
from frappe.tests.utils import FrappeTestCase

from revenue_budget.maintenance import backfill_budgets, fill_missing_line_defaults
from revenue_budget.patches import fill_missing_item_data
from revenue_budget.tests.utils import (
	ensure_account,
	ensure_cost_center,
	item_default,
	make_brand,
	make_budget,
	make_change,
	make_cost_plan,
	make_sample_sales,
	setup_cost_master_data,
	setup_master_data,
)

NEW_HEAD = ("series", "sales_channel", "period_start", "period_end", "customer_group", "territory")
NEW_LINE = ("sales_row_id", "discount_mode", "product_cost_center", "income_account")
DERIVED_LINE = ("planned_return_amount", "planned_final_net_revenue", "planned_final_net_revenue_base")
ENTERED = (
	"item_code", "planned_qty", "planned_rate", "planned_discount_percentage", "planned_return_quantity",
	"planned_gross_revenue", "planned_discount_amount", "planned_net_revenue", "planned_net_revenue_base",
)


class TestBackfill(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.data = setup_master_data()

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def make_legacy(self):
		"""Two revisions shaped like budgets entered before the new fields existed."""
		first = make_budget(self.data)
		request = make_change(first, "Price Change", [dict(item_code="RB-ITEM-A", new_rate=12)])
		second = frappe.get_doc("Customer Revenue Budget", request.result_budget)
		for budget in (first, second):
			frappe.db.set_value("Customer Revenue Budget", budget.name, dict.fromkeys(NEW_HEAD), update_modified=False)
			for row in budget.items:
				blank = dict.fromkeys(NEW_LINE)
				blank.update(dict.fromkeys(DERIVED_LINE, 0))
				frappe.db.set_value("Revenue Budget Item", row.name, blank, update_modified=False)
		frappe.db.delete("Revenue Budget Series", {"name": first.series})
		return first.name, second.name

	def snapshot(self, names):
		return [frappe.get_doc("Customer Revenue Budget", name).as_dict() for name in names]

	def test_backfill_fills_new_fields_and_keeps_entered_values(self):
		first, second = self.make_legacy()
		before = self.snapshot([first, second])
		report = backfill_budgets()
		self.assertFalse(report.skipped)
		self.assertFalse(report.conflicts)
		old, new = (frappe.get_doc("Customer Revenue Budget", name) for name in (first, second))

		self.assertEqual(old.series, new.series)
		series = frappe.get_doc("Revenue Budget Series", new.series)
		self.assertEqual(series.last_revision_no, 2)
		self.assertEqual(series.active_budget, new.name)
		for budget in (old, new):
			self.assertEqual(budget.sales_channel, "Local")
			self.assertEqual(budget.is_export, 0)
			self.assertEqual(str(budget.period_start), "2027-01-01")
			self.assertEqual(budget.territory, frappe.db.get_value("Customer", budget.customer, "territory"))
		self.assertEqual((old.budget_status, new.budget_status), ("Superseded", "Active"))

		# A revision keeps the line identity of the budget it replaced.
		old_ids = {row.item_code: row.sales_row_id for row in old.items}
		new_ids = {row.item_code: row.sales_row_id for row in new.items}
		self.assertTrue(all(old_ids.values()))
		self.assertEqual(old_ids, new_ids)

		for was, now in zip(before, (old, new)):
			for row_was, row_now in zip(was["items"], now.items):
				for field in ENTERED:
					self.assertEqual(row_was[field], row_now.get(field), field)
			self.assertEqual(was["total_net_revenue_base"], now.total_net_revenue_base)
		line = next(row for row in new.items if row.item_code == "RB-ITEM-A")
		# 100 x 12 less 10% = 1,080; return 5 x 10.8 = 54.
		self.assertEqual(line.planned_return_amount, 54)
		self.assertEqual(line.planned_final_net_revenue_base, 1026)
		self.assertEqual(new.total_qty, 150)

	def test_backfill_can_run_again(self):
		names = self.make_legacy()
		backfill_budgets()
		first_run = self.snapshot(names)
		backfill_budgets()
		self.assertEqual(first_run, self.snapshot(names))

	def test_dry_run_changes_nothing(self):
		names = self.make_legacy()
		before = self.snapshot(names)
		report = backfill_budgets(dry_run=True)
		self.assertEqual(report.budgets >= 2, True)
		self.assertEqual(before, self.snapshot(names))

	def test_missing_defaults_are_filled_later_from_item_then_group(self):
		budget = make_budget(
			self.data, items=[dict(item_code="RB-ITEM-C", planned_qty=5, planned_rate=10), dict(item_code="RB-ITEM-D", planned_qty=5, planned_rate=10)]
		)
		self.assertFalse(budget.items[0].product_cost_center)
		company = self.data.company
		centers = frappe.get_all("Cost Center", {"company": company, "is_group": 0}, pluck="name", limit=1)
		accounts = frappe.get_all("Account", {"company": company, "is_group": 0, "root_type": "Income"}, pluck="name", limit=2)
		group = frappe.get_doc("Item Group", frappe.db.get_value("Item", "RB-ITEM-C", "item_group"))
		group.append("item_group_defaults", item_default(company, selling_cost_center=centers[0], income_account=accounts[0]))
		group.save(ignore_permissions=True)
		item = frappe.get_doc("Item", "RB-ITEM-C")
		item.append("item_defaults", item_default(company, income_account=accounts[1]))
		item.save(ignore_permissions=True)

		result = fill_missing_line_defaults(company=company, drafts_only=0)
		self.assertGreaterEqual(result.lines_filled, 2)
		budget.reload()
		by_item = {row.item_code: row for row in budget.items}
		# The item's own account wins; its missing cost center comes from the group.
		self.assertEqual(by_item["RB-ITEM-C"].income_account, accounts[1])
		self.assertEqual(by_item["RB-ITEM-C"].product_cost_center, centers[0])
		self.assertEqual(by_item["RB-ITEM-D"].income_account, accounts[0])
		self.assertEqual(budget.docstatus, 1)

	def test_fill_uses_the_brand_and_leaves_approved_budgets_alone_by_default(self):
		company = self.data.company
		items = [dict(item_code="RB-ITEM-C", planned_qty=5, planned_rate=10)]
		approved = make_budget(self.data, items=items)
		draft = make_budget(self.data, customer=self.data.safa, items=items, submit=False)
		center = ensure_cost_center(company, "8003", "RB Center 8003")
		account = ensure_account(company, "RB Income 8003", "Income")
		make_brand("RB Brand", ["RB-ITEM-C"], {company: dict(selling_cost_center=center, income_account=account)})

		def filled(budget):
			budget.reload()
			return budget.items[0].brand, budget.items[0].product_cost_center, budget.items[0].income_account

		fill_missing_line_defaults(company=company)
		self.assertEqual(filled(draft), ("RB Brand", center, account))
		self.assertEqual(filled(approved), (None, None, None))
		# The page sends the cleared checkbox as text.
		fill_missing_line_defaults(company=company, drafts_only="0")
		self.assertEqual(filled(approved), ("RB Brand", center, account))

	def test_patch_refills_approved_budgets_and_keeps_existing_values(self):
		company = self.data.company
		budget = make_budget(self.data, items=[dict(item_code=code, planned_qty=5, planned_rate=10) for code in ("RB-ITEM-C", "RB-ITEM-D")])
		center = ensure_cost_center(company, "8003", "RB Center 8003")
		account = ensure_account(company, "RB Income 8003", "Income")
		kept = ensure_account(company, "RB Income 8001", "Income")
		make_brand("RB Brand", ["RB-ITEM-C", "RB-ITEM-D"], {company: dict(selling_cost_center=center, income_account=account)})
		frappe.get_doc({"doctype": "Brand", "brand": "RB Old Brand"}).insert(ignore_permissions=True)
		first, second = (row.name for row in budget.items)
		frappe.db.set_value("Revenue Budget Item", first, {"item_name": None, "item_group": None, "uom": None})
		frappe.db.set_value("Revenue Budget Item", second, {"brand": "RB Old Brand", "income_account": kept})
		modified = frappe.db.get_value("Customer Revenue Budget", budget.name, "modified")

		fill_missing_item_data.execute()
		budget.reload()
		one, two = budget.items
		self.assertEqual((one.brand, one.product_cost_center, one.income_account), ("RB Brand", center, account))
		self.assertEqual((one.item_name, one.uom), ("RB-ITEM-C", "Nos"))
		self.assertEqual(one.item_group, frappe.db.get_value("Item", "RB-ITEM-C", "item_group"))
		# Its own brand has no defaults, and neither the brand nor the account it holds is replaced.
		self.assertEqual((two.brand, two.product_cost_center, two.income_account), ("RB Old Brand", None, kept))
		self.assertEqual((budget.budget_status, budget.docstatus, budget.modified), ("Active", 1, modified))

	def test_fill_names_the_cost_plans_whose_sales_changed(self):
		data = setup_cost_master_data(self.data)
		budgets = make_sample_sales(data)
		plan = make_cost_plan(data)
		line = budgets[0].items[0].name
		frappe.db.set_value("Revenue Budget Item", line, "income_account", None)
		self.assertEqual(fill_missing_line_defaults(company=data.company, drafts_only=0).revise_cost_plans, [])
		frappe.db.set_value("Revenue Budget Item", line, "product_cost_center", None)
		self.assertEqual(fill_missing_line_defaults(company=data.company, drafts_only=0).revise_cost_plans, [plan.name])
