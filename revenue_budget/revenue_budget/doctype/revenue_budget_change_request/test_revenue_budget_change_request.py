import frappe
from frappe.tests.utils import FrappeTestCase

from revenue_budget.tests.utils import make_budget, make_change, review_sales, setup_master_data


class TestRevenueBudgetChangeRequest(FrappeTestCase):
	"""RB01: every change type produces one complete, active revision."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.data = setup_master_data()

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def revise(self, change_type, details=None, **head):
		budget = make_budget(self.data)
		request = make_change(budget, change_type, details, **head)
		budget.reload()
		return budget, request, frappe.get_doc("Customer Revenue Budget", request.result_budget)

	def assert_revision_complete(self, old, new):
		self.assertEqual(old.budget_status, "Superseded")
		self.assertEqual(old.superseded_by, new.name)
		self.assertEqual(new.budget_status, "Active")
		self.assertEqual(new.supersedes, old.name)
		self.assertEqual(new.revision_no, old.revision_no + 1)
		self.assertEqual(new.customer_category, old.customer_category)
		self.assertEqual(new.sales_channel, old.sales_channel)
		active = frappe.get_all(
			"Customer Revenue Budget", {"series_key": old.series_key, "budget_status": "Active"}, pluck="name"
		)
		self.assertEqual(active, [new.name])

	def line(self, budget, item_code):
		return next(row for row in budget.items if row.item_code == item_code)

	def assert_untouched_line_kept(self, old, new):
		before, after = self.line(old, "RB-ITEM-B"), self.line(new, "RB-ITEM-B")
		self.assertEqual(after.planned_return_quantity, 3)
		self.assertEqual(after.sales_row_id, before.sales_row_id)
		self.assertEqual(after.previous_row, before.name)

	def test_price_change(self):
		old, _request, new = self.revise("Price Change", [dict(item_code="RB-ITEM-A", new_rate=12)])
		self.assert_revision_complete(old, new)
		self.assert_untouched_line_kept(old, new)
		line = self.line(new, "RB-ITEM-A")
		self.assertEqual(line.planned_rate, 12)
		self.assertEqual(line.planned_return_quantity, 5)
		self.assertEqual(line.sales_row_id, self.line(old, "RB-ITEM-A").sales_row_id)

	def test_quantity_change(self):
		old, _request, new = self.revise("Quantity Change", [dict(item_code="RB-ITEM-A", new_qty=120)])
		self.assert_revision_complete(old, new)
		self.assert_untouched_line_kept(old, new)
		self.assertEqual(self.line(new, "RB-ITEM-A").planned_qty, 120)
		self.assertEqual(self.line(new, "RB-ITEM-A").planned_return_quantity, 5)

	def test_price_and_quantity_change(self):
		old, request, new = self.revise(
			"Price and Quantity Change", [dict(item_code="RB-ITEM-A", new_qty=200, new_rate=11)]
		)
		self.assert_revision_complete(old, new)
		self.assert_untouched_line_kept(old, new)
		# 200 x 11 less 10% = 1,980 against 100 x 10 less 10% = 900.
		self.assertEqual(request.impact_net_revenue, 1080)
		self.assertEqual(new.total_net_revenue_base - old.total_net_revenue_base, request.impact_net_revenue)

	def test_discount_change(self):
		old, _request, new = self.revise(
			"Discount Change", [dict(item_code="RB-ITEM-A", new_discount_percentage=25)]
		)
		self.assert_revision_complete(old, new)
		self.assert_untouched_line_kept(old, new)
		self.assertEqual(self.line(new, "RB-ITEM-A").planned_net_revenue, 750)

	def test_discount_change_to_unit_amount(self):
		_old, _request, new = self.revise(
			"Discount Change", [dict(item_code="RB-ITEM-A", new_discount_unit_amount=1)]
		)
		line = self.line(new, "RB-ITEM-A")
		self.assertEqual(line.discount_mode, "Unit Amount")
		self.assertEqual(line.planned_discount_amount, 100)

	def test_return_quantity_change(self):
		old, _request, new = self.revise(
			"Return Quantity Change", [dict(item_code="RB-ITEM-A", new_return_quantity=8)]
		)
		self.assert_revision_complete(old, new)
		self.assert_untouched_line_kept(old, new)
		self.assertEqual(self.line(new, "RB-ITEM-A").planned_return_quantity, 8)

	def test_exchange_rate_change(self):
		old, _request, new = self.revise("Exchange Rate Change", new_exchange_rate=2)
		self.assert_revision_complete(old, new)
		self.assert_untouched_line_kept(old, new)
		self.assertEqual(new.total_net_revenue_base, 2 * old.total_net_revenue_base)
		self.assertEqual(self.line(new, "RB-ITEM-A").planned_return_quantity, 5)

	def test_add_item(self):
		old, _request, new = self.revise(
			"Add Item", [dict(new_item_code="RB-ITEM-C", new_qty=10, new_rate=5, new_discount_percentage=0)]
		)
		self.assert_revision_complete(old, new)
		self.assert_untouched_line_kept(old, new)
		self.assertEqual(len(new.items), 3)
		added = self.line(new, "RB-ITEM-C")
		self.assertTrue(added.sales_row_id)
		self.assertNotIn(added.sales_row_id, [row.sales_row_id for row in old.items])

	def test_remove_item(self):
		old, _request, new = self.revise("Remove Item", [dict(item_code="RB-ITEM-A")])
		self.assert_revision_complete(old, new)
		self.assert_untouched_line_kept(old, new)
		self.assertEqual([row.item_code for row in new.items], ["RB-ITEM-B"])

	def test_replace_item(self):
		old, _request, new = self.revise(
			"Replace Item",
			[dict(item_code="RB-ITEM-A", new_item_code="RB-ITEM-C", new_qty=10, new_rate=5, new_discount_percentage=0)],
		)
		self.assert_revision_complete(old, new)
		self.assert_untouched_line_kept(old, new)
		self.assertEqual([row.item_code for row in new.items], ["RB-ITEM-C", "RB-ITEM-B"])
		substitute = self.line(new, "RB-ITEM-C")
		# The return of the replaced item is not carried to its substitute.
		self.assertEqual(substitute.planned_return_quantity, 0)
		self.assertNotEqual(substitute.sales_row_id, self.line(old, "RB-ITEM-A").sales_row_id)

	def test_cancel_budget_leaves_no_active_revision(self):
		budget = make_budget(self.data)
		request = make_change(budget, "Cancel Budget")
		budget.reload()
		self.assertEqual(budget.budget_status, "Cancelled")
		self.assertEqual(request.impact_net_revenue, -budget.total_net_revenue_base)
		self.assertFalse(
			frappe.get_all("Customer Revenue Budget", {"series_key": budget.series_key, "budget_status": "Active"})
		)
		self.assertIsNone(frappe.db.get_value("Revenue Budget Series", budget.series, "active_budget"))

	def test_quantity_below_return_is_rejected(self):
		budget = make_budget(self.data)
		with self.assertRaises(frappe.ValidationError):
			make_change(budget, "Quantity Change", [dict(item_code="RB-ITEM-A", new_qty=4)])

	def test_second_request_on_superseded_budget_is_rejected(self):
		budget = make_budget(self.data)
		first = make_change(budget, "Price Change", [dict(item_code="RB-ITEM-A", new_rate=12)], submit=False)
		second = make_change(budget, "Price Change", [dict(item_code="RB-ITEM-A", new_rate=13)], submit=False)
		review_sales(first)
		with self.assertRaises(frappe.ValidationError):
			review_sales(second)
		active = frappe.get_all(
			"Customer Revenue Budget", {"series_key": budget.series_key, "budget_status": "Active"}, pluck="name"
		)
		self.assertEqual(active, [first.result_budget])

	def test_failed_revision_rolls_back_completely(self):
		budget = make_budget(self.data)
		request = make_change(
			budget, "Replace Item",
			[dict(item_code="RB-ITEM-A", new_item_code="RB-ITEM-C", new_qty=10, new_rate=5, new_discount_percentage=0)],
			submit=False,
		)
		frappe.db.savepoint("before_failed_revision")
		frappe.db.set_value("Item", "RB-ITEM-C", "item_name", "RB-ITEM-C")
		frappe.db.delete("Item", {"name": "RB-ITEM-C"})
		with self.assertRaises(frappe.ValidationError):
			review_sales(request)
		frappe.db.rollback(save_point="before_failed_revision")
		budget.reload()
		self.assertEqual(budget.budget_status, "Active")
		self.assertFalse(budget.superseded_by)
		self.assertEqual(frappe.db.get_value("Revenue Budget Series", budget.series, "active_budget"), budget.name)

	def test_cancellation_also_needs_a_reviewer(self):
		budget = make_budget(self.data)
		request = make_change(budget, "Cancel Budget", submit=False)
		with self.assertRaises(frappe.PermissionError):
			request.submit()
		self.assertEqual(frappe.db.get_value(budget.doctype, budget.name, "budget_status"), "Active")
