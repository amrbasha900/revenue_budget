import frappe
from frappe.tests.utils import FrappeTestCase

from revenue_budget.maintenance import backfill_budgets, fill_missing_line_defaults
from revenue_budget.tests.utils import item_default, make_budget, make_change, setup_master_data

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

		result = fill_missing_line_defaults(company=company)
		self.assertGreaterEqual(result.lines_filled, 2)
		budget.reload()
		by_item = {row.item_code: row for row in budget.items}
		# The item's own account wins; its missing cost center comes from the group.
		self.assertEqual(by_item["RB-ITEM-C"].income_account, accounts[1])
		self.assertEqual(by_item["RB-ITEM-C"].product_cost_center, centers[0])
		self.assertEqual(by_item["RB-ITEM-D"].income_account, accounts[0])
		self.assertEqual(budget.docstatus, 1)
