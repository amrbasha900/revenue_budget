import frappe
from frappe.tests.utils import FrappeTestCase

from revenue_budget.tests.utils import ROLES_SALES, ensure_user, make_budget, review_sales, setup_master_data

BUDGET = "Customer Revenue Budget"
MANAGER = "rb.bulk.manager@example.com"
NILE_ONLY = "rb.bulk.nile@example.com"
NILE_REVIEWER = "rb.bulk.nile.reviewer@example.com"


def restrict(user, doctype, value):
	if not frappe.db.exists("User Permission", {"user": user, "allow": doctype, "for_value": value}):
		frappe.get_doc(
			{"doctype": "User Permission", "user": user, "allow": doctype, "for_value": value, "apply_to_all_doctypes": 1}
		).insert(ignore_permissions=True)


class TestRevenueBudgetBulkUpdate(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.data = setup_master_data()
		ensure_user(MANAGER, ROLES_SALES)
		ensure_user(NILE_ONLY, ROLES_SALES)
		restrict(NILE_ONLY, "Customer", cls.data.nile)
		ensure_user(NILE_REVIEWER, ROLES_SALES)
		restrict(NILE_REVIEWER, "Customer", cls.data.nile)
		frappe.db.commit()  # nosemgrep: users are shared by the tests below

	def setUp(self):
		data = self.data
		self.nile = make_budget(
			data, customer=data.nile,
			items=[
				dict(item_code="RB-ITEM-A", planned_qty=100, planned_rate=10),
				dict(item_code="RB-ITEM-B", planned_qty=50, planned_rate=20, planned_discount_percentage=10),
			],
		)
		self.safa = make_budget(
			data, customer=data.safa, submit=False,
			items=[dict(item_code="RB-ITEM-A", planned_qty=40, planned_rate=10)],
		)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def bulk(self, **values):
		doc = frappe.new_doc("Revenue Budget Bulk Update")
		doc.update(
			{
				"company": self.data.company, "fiscal_year": self.data.fiscal_year, "budget_month": "January",
				"reason": "Annual price review", "customer_scope": "All Customers", "item_scope": "All Items",
			}
		)
		for key in ("customers", "items"):
			for value in values.pop(key, []):
				doc.append(key, {"customer" if key == "customers" else "item_code": value})
		doc.update(values)
		return doc.insert()

	def active(self, customer):
		name = frappe.db.get_value(
			BUDGET, {"company": self.data.company, "customer": customer, "budget_month": "January", "budget_status": "Active"}
		)
		return frappe.get_doc(BUDGET, name)

	def test_preview_changes_nothing(self):
		doc = self.bulk(qty_change_percent=10)
		doc.preview()
		self.assertEqual(doc.status, "Previewed")
		self.assertEqual((doc.budgets_count, doc.lines_count, doc.errors_count), (2, 3, 0))
		self.assertEqual((doc.old_qty, doc.new_qty), (190, 209))
		self.assertEqual(self.active(self.data.nile).name, self.nile.name)
		self.assertEqual(frappe.db.get_value("Revenue Budget Item", {"parent": self.safa.name}, "planned_qty"), 40)

	def test_apply_revises_approved_and_edits_drafts(self):
		doc = self.bulk(qty_change_percent=10, rate_change_percent=5)
		doc.preview()
		doc = frappe.get_doc(doc.doctype, doc.name)
		review_sales(doc, MANAGER, bulk=True)
		self.assertEqual(doc.status, "Applied")
		revised = self.active(self.data.nile)
		self.assertNotEqual(revised.name, self.nile.name)
		self.assertEqual(revised.revision_no, 2)
		self.assertEqual(frappe.db.get_value(BUDGET, self.nile.name, "budget_status"), "Superseded")
		lines = {row.item_code: row for row in revised.items}
		self.assertEqual((lines["RB-ITEM-A"].planned_qty, lines["RB-ITEM-A"].planned_rate), (110, 10.5))
		self.assertEqual((lines["RB-ITEM-B"].planned_qty, lines["RB-ITEM-B"].planned_rate), (55, 21))
		# The discount percentage and the line identity survive the revision.
		self.assertEqual(lines["RB-ITEM-B"].planned_discount_percentage, 10)
		self.assertEqual(
			{row.sales_row_id for row in revised.items}, {row.sales_row_id for row in self.nile.items}
		)
		draft = frappe.get_doc(BUDGET, self.safa.name)
		self.assertEqual((draft.docstatus, draft.items[0].planned_qty, draft.items[0].planned_rate), (0, 44, 10.5))
		by_budget = {row.budget: row for row in doc.results}
		self.assertEqual(by_budget[self.nile.name].action, "Revision Created")
		self.assertEqual(by_budget[self.nile.name].result_budget, revised.name)
		self.assertEqual(by_budget[self.safa.name].action, "Draft Edited")
		request = frappe.get_doc("Revenue Budget Change Request", by_budget[self.nile.name].change_request)
		self.assertEqual((request.bulk_update, request.docstatus), (doc.name, 1))
		self.assertEqual(doc.new_net_base, revised.total_net_revenue_base + draft.total_net_revenue_base)

	def test_cannot_apply_twice_or_without_preview(self):
		doc = self.bulk(rate_change_percent=5)
		with self.assertRaises(frappe.ValidationError):
			review_sales(doc, MANAGER, bulk=True)
		doc.preview()
		review_sales(doc, MANAGER, bulk=True)
		with self.assertRaises(frappe.ValidationError):
			review_sales(doc, MANAGER, bulk=True)
		with self.assertRaises(frappe.ValidationError):
			frappe.get_doc(doc.doctype, doc.name).preview()
		self.assertEqual(self.active(self.data.nile).revision_no, 2)

	def test_stale_preview_is_refused(self):
		doc = self.bulk(qty_change_percent=10)
		doc.preview()
		draft = frappe.get_doc(BUDGET, self.safa.name)
		draft.items[0].planned_qty = 80
		draft.save()
		with self.assertRaises(frappe.ValidationError):
			review_sales(doc, MANAGER, bulk=True)
		self.assertEqual(self.active(self.data.nile).name, self.nile.name)

	def test_editing_inputs_clears_the_preview(self):
		doc = self.bulk(qty_change_percent=10)
		doc.preview()
		doc.qty_change_percent = 20
		doc.save()
		self.assertEqual((doc.status, doc.preview_hash, len(doc.results)), ("Draft", None, 0))

	def test_one_error_applies_nothing(self):
		make_budget(
			self.data, customer=self.data.nile, month="February",
			items=[dict(item_code="RB-ITEM-A", planned_qty=100, planned_rate=10, planned_return_quantity=95)],
		)
		other = make_budget(
			self.data, customer=self.data.safa, month="February",
			items=[dict(item_code="RB-ITEM-A", planned_qty=100, planned_rate=10)],
		)
		doc = self.bulk(budget_month="February", qty_change_percent=-10)
		doc.preview()
		self.assertEqual(doc.errors_count, 1)
		with self.assertRaises(frappe.ValidationError):
			review_sales(doc, MANAGER, bulk=True)
		self.assertEqual(frappe.db.get_value(BUDGET, other.name, "budget_status"), "Active")

	def test_customer_and_item_scopes(self):
		doc = self.bulk(customer_scope="Selected Customers", customers=[self.data.nile],
			item_scope="Selected Items", items=["RB-ITEM-B"], rate_change_percent=10)
		doc.preview()
		self.assertEqual((doc.budgets_count, doc.lines_count), (1, 1))
		review_sales(doc, MANAGER, bulk=True)
		lines = {row.item_code: row for row in self.active(self.data.nile).items}
		self.assertEqual((lines["RB-ITEM-A"].planned_rate, lines["RB-ITEM-B"].planned_rate), (10, 22))
		self.assertEqual(frappe.db.get_value("Revenue Budget Item", {"parent": self.safa.name}, "planned_rate"), 10)

		by_channel = self.bulk(customer_scope="Sales Channel", sales_channel="Export", qty_change_percent=10)
		by_channel.preview()
		self.assertEqual(by_channel.budgets_count, 0)
		with self.assertRaises(frappe.ValidationError):
			review_sales(by_channel, MANAGER, bulk=True)

	def test_whole_unit_rounding(self):
		budget = make_budget(
			self.data, customer=self.data.nile, month="March",
			items=[dict(item_code="RB-ITEM-A", planned_qty=33, planned_rate=10)],
		)
		doc = self.bulk(budget_month="March", qty_change_percent=5)
		doc.preview()
		review_sales(doc, MANAGER, bulk=True)
		revised = frappe.get_doc(BUDGET, doc.results[0].result_budget)
		# 33 x 1.05 = 34.65: a whole-number unit is rounded half up to 35.
		self.assertEqual(revised.items[0].planned_qty, 35)
		self.assertEqual(revised.amended_from or budget.name, budget.name)

	def test_only_permitted_budgets_change(self):
		frappe.set_user(NILE_ONLY)
		doc = self.bulk(qty_change_percent=10)
		doc.preview()
		self.assertEqual((doc.budgets_count, doc.skipped_count), (1, 1))
		review_sales(doc, NILE_REVIEWER, bulk=True)
		frappe.set_user("Administrator")
		self.assertEqual(self.active(self.data.nile).items[0].planned_qty, 110)
		self.assertEqual(frappe.db.get_value("Revenue Budget Item", {"parent": self.safa.name}, "planned_qty"), 40)

	def test_previewer_cannot_apply_changes_to_an_active_budget(self):
		doc = self.bulk(qty_change_percent=10)
		doc.preview()
		with self.assertRaises(frappe.PermissionError):
			doc.apply()
		self.assertEqual(self.active(self.data.nile).name, self.nile.name)
		self.assertEqual(frappe.db.get_value("Revenue Budget Item", {"parent": self.safa.name}, "planned_qty"), 40)

	def test_reviewer_cannot_replace_the_saved_preview(self):
		doc = self.bulk(qty_change_percent=10)
		doc.preview()
		doc.qty_change_percent = 20
		doc.preview_hash = doc.plan_hash(doc.build_plan()[0])
		with self.assertRaises(frappe.ValidationError):
			review_sales(doc, MANAGER, bulk=True)
		self.assertEqual(self.active(self.data.nile).name, self.nile.name)

	def test_draft_only_batch_stays_a_draft(self):
		doc = self.bulk(customer_scope="Selected Customers", customers=[self.data.safa], qty_change_percent=10)
		doc.preview()
		doc.apply()
		self.assertEqual(frappe.db.get_value(BUDGET, self.safa.name, "docstatus"), 0)

	def test_validation(self):
		with self.assertRaises(frappe.ValidationError):
			self.bulk()
		with self.assertRaises(frappe.ValidationError):
			self.bulk(qty_change_percent=-100)
		with self.assertRaises(frappe.ValidationError):
			self.bulk(customer_scope="Selected Customers", qty_change_percent=5)
