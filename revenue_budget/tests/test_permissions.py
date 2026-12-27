import frappe
from frappe import client
from frappe.tests.utils import FrappeTestCase

from revenue_budget import commercial_forecast
from revenue_budget.dashboard import get_dashboard
from revenue_budget.revenue_budget.report import mix_dashboard
from revenue_budget.revenue_budget.report.mix_common import fetch_rows
from revenue_budget.revenue_budget.report.revenue_budget_mix_analysis import revenue_budget_mix_analysis
from revenue_budget.revenue_budget.report.revenue_budget_monthly_mix import revenue_budget_monthly_mix
from revenue_budget.revenue_budget.report.revenue_budget_summary import revenue_budget_summary
from revenue_budget.tests.utils import (
	ROLES_SALES,
	ensure_customer,
	ensure_user,
	make_budget,
	make_change,
	make_cost_plan,
	make_sample_sales,
	setup_cost_master_data,
	setup_master_data,
)

FULL = "rb.full@example.com"
ONE_CUSTOMER = "rb.nile@example.com"
OTHER_COMPANY = "rb.companyb@example.com"
NO_READ = "rb.none@example.com"
ONE_GROUP = "rb.group@example.com"


def restrict(user, doctype, value):
	if not frappe.db.exists("User Permission", {"user": user, "allow": doctype, "for_value": value}):
		frappe.get_doc(
			{"doctype": "User Permission", "user": user, "allow": doctype, "for_value": value, "apply_to_all_doctypes": 1}
		).insert(ignore_permissions=True)


class TestBudgetPermissions(FrappeTestCase):
	"""RB04: a restricted user never sees another customer's rows, totals or denominators."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.data = data = setup_master_data()
		data.percent = ensure_customer("RB Test 100% Trade")
		for user in (FULL, ONE_CUSTOMER, OTHER_COMPANY):
			ensure_user(user, ROLES_SALES)
		ensure_user(NO_READ, ("Stock User",))
		restrict(ONE_CUSTOMER, "Customer", data.nile)
		restrict(OTHER_COMPANY, "Company", data.company_b)
		frappe.db.commit()  # nosemgrep: users and restrictions are shared by the tests below

	def setUp(self):
		data = self.data
		make_budget(data, customer=data.nile, items=[dict(item_code="RB-ITEM-A", planned_qty=10, planned_rate=10)])
		make_budget(data, customer=data.safa, items=[dict(item_code="RB-ITEM-A", planned_qty=30, planned_rate=10)])
		make_budget(data, customer=data.percent, items=[dict(item_code="RB-ITEM-B", planned_qty=5, planned_rate=10)])
		make_budget(
			data, customer=data.nile, company=data.company_b, customer_category=data.category_b,
			items=[dict(item_code="RB-ITEM-A", planned_qty=7, planned_rate=10)],
		)
		self.filters = {"company": data.company, "fiscal_year": data.fiscal_year}

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def customers(self, rows):
		return {row.get("customer") for row in rows}

	def test_full_user_sees_the_company(self):
		frappe.set_user(FULL)
		data = self.data
		self.assertEqual(self.customers(fetch_rows(self.filters)), {data.nile, data.safa, data.percent})
		board = get_dashboard(**self.filters)
		self.assertEqual(board["net"], 450)
		self.assertEqual(board["customer_count"], 3)
		self.assertFalse(board["partial_scope"])

	def test_one_customer_user_sees_only_that_customer(self):
		frappe.set_user(ONE_CUSTOMER)
		data = self.data
		self.assertEqual(self.customers(fetch_rows(self.filters)), {data.nile})
		board = get_dashboard(**self.filters)
		# Totals, counts and shares are built only from the permitted budgets.
		self.assertEqual(board["net"], 100)
		self.assertEqual(board["customer_count"], 1)
		self.assertEqual(board["top_customers"][0]["share"], 100)
		self.assertTrue(board["partial_scope"])
		self.assertEqual({row["code"] for row in board["top_customers"]}, {data.nile})

		mix = mix_dashboard.get_dashboard(self.filters)
		self.assertNotIn(data.safa, frappe.as_json(mix))
		_columns, rows, *_rest = revenue_budget_mix_analysis.execute(self.filters)
		self.assertNotIn(data.safa, frappe.as_json(rows))
		_columns, rows, *_rest = revenue_budget_monthly_mix.execute(self.filters)
		self.assertNotIn(data.safa, frappe.as_json(rows))

	def test_summary_without_filters_is_scoped_on_the_server(self):
		frappe.set_user(ONE_CUSTOMER)
		_columns, rows = revenue_budget_summary.execute({})
		self.assertEqual(self.customers(rows), {self.data.nile})
		frappe.set_user(FULL)
		_columns, rows = revenue_budget_summary.execute({})
		self.assertTrue({self.data.nile, self.data.safa, self.data.percent} <= self.customers(rows))

	def test_customer_name_with_percent_sign(self):
		frappe.set_user(FULL)
		filters = dict(self.filters, customer=self.data.percent)
		self.assertEqual(self.customers(fetch_rows(filters)), {self.data.percent})
		_columns, rows = revenue_budget_summary.execute(filters)
		self.assertEqual(self.customers(rows), {self.data.percent})
		self.assertEqual(get_dashboard(**filters)["net"], 50)

	def test_user_of_another_company_is_refused(self):
		frappe.set_user(OTHER_COMPANY)
		with self.assertRaises(frappe.PermissionError):
			fetch_rows(self.filters)
		with self.assertRaises(frappe.PermissionError):
			get_dashboard(**self.filters)
		_columns, rows = revenue_budget_summary.execute({})
		self.assertEqual({row.company for row in rows}, {self.data.company_b})

	def test_user_without_read_is_refused(self):
		frappe.set_user(NO_READ)
		for call in (
			lambda: fetch_rows(self.filters),
			lambda: get_dashboard(**self.filters),
			lambda: revenue_budget_summary.execute({}),
		):
			with self.assertRaises(frappe.PermissionError):
				call()

	def test_sales_roles_can_select_the_customer_category(self):
		frappe.set_user(FULL)
		self.assertTrue(frappe.has_permission("Revenue Budget Customer Category", "select"))
		self.assertTrue(frappe.has_permission("Revenue Budget Customer Category", "read", self.data.category))
		self.assertFalse(frappe.has_permission("Revenue Budget Customer Category", "write"))

	def test_yearly_sales_refuse_a_partial_scope(self):
		data = self.data
		year = int(str(self.data.fiscal_year)[:4])
		frappe.set_user(ONE_CUSTOMER)
		monthly, count = commercial_forecast.sales_for_year(data.company, data.nile, year)
		self.assertEqual(count, 1)
		with self.assertRaises(frappe.PermissionError):
			commercial_forecast.sales_for_year(data.company, data.safa, year)


class TestDocumentsAboutCustomers(FrappeTestCase):
	"""A cost plan names customers in its table, a bulk update too, and a change request only names the budget: each
	is hidden with its rows from whoever may not read those customers or that company."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.data = data = setup_cost_master_data(setup_master_data())
		cls.group = "RB Test Group"
		if not frappe.db.exists("Customer Group", cls.group):
			frappe.get_doc(doctype="Customer Group", customer_group_name=cls.group, parent_customer_group="All Customer Groups").insert()
		for user in (FULL, ONE_CUSTOMER, OTHER_COMPANY, ONE_GROUP):
			ensure_user(user, (*ROLES_SALES, "Accounts Manager"))
		restrict(ONE_CUSTOMER, "Customer", data.nile)
		restrict(OTHER_COMPANY, "Company", data.company_b)
		restrict(ONE_GROUP, "Customer Group", cls.group)
		frappe.db.commit()  # nosemgrep: users and restrictions are shared by the tests below

	def setUp(self):
		data = self.data
		frappe.db.set_value("Customer", data.nile, "customer_group", self.group)
		self.budgets = make_sample_sales(data)
		self.cost = make_cost_plan(data)
		self.requests = {
			budget.customer: make_change(budget, "Price Change", [dict(item_code="RB-ITEM-A", new_rate=30)], submit=False).name
			for budget in self.budgets
		}
		self.bulk = frappe.get_doc(
			doctype="Revenue Budget Bulk Update", company=data.company, fiscal_year=data.fiscal_year, budget_month="January", reason="test",
			customer_scope="Selected Customers", customers=[dict(customer=data.safa)], item_scope="All Items", rate_change_percent=1,
		).insert()

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def names(self, doctype, field="name", parent=None):
		return {row[field] for row in client.get_list(doctype, fields=[field], limit_page_length=0, parent=parent)}

	def test_a_user_without_limits_reads_them(self):
		frappe.set_user(FULL)
		data = self.data
		self.assertTrue({data.nile, data.safa} <= self.names("Item Cost Plan Share", "customer", "Item Cost Plan"))
		self.assertTrue(set(self.requests.values()) <= self.names("Revenue Budget Change Request"))
		self.assertIn(self.bulk.name, self.names("Revenue Budget Bulk Update"))
		for doctype, name in (("Item Cost Plan", self.cost.name), ("Revenue Budget Bulk Update", self.bulk.name)):
			self.assertTrue(frappe.has_permission(doctype, "read", name))

	def test_a_cost_plan_with_the_costs_of_other_customers(self):
		for user in (ONE_CUSTOMER, ONE_GROUP):
			frappe.set_user(user)
			self.assertNotIn(self.data.safa, self.names("Item Cost Plan Share", "customer", "Item Cost Plan"), user)
			self.assertNotIn(self.cost.name, self.names("Item Cost Plan"), user)
			self.assertFalse(frappe.has_permission("Item Cost Plan", "read", self.cost.name), user)

	def test_a_change_of_the_budget_of_another_customer(self):
		mine, other = self.requests[self.data.nile], self.requests[self.data.safa]
		for user in (ONE_CUSTOMER, ONE_GROUP):
			frappe.set_user(user)
			seen = self.names("Revenue Budget Change Request")
			self.assertIn(mine, seen, user)
			self.assertNotIn(other, seen, user)
			self.assertNotIn(other, self.names("Revenue Budget Change Detail", "parent", "Revenue Budget Change Request"), user)
			self.assertTrue(frappe.has_permission("Revenue Budget Change Request", "read", mine), user)
			self.assertFalse(frappe.has_permission("Revenue Budget Change Request", "read", other), user)

	def test_a_change_of_the_budget_of_another_company(self):
		frappe.set_user(OTHER_COMPANY)
		self.assertFalse(set(self.requests.values()) & self.names("Revenue Budget Change Request"))
		self.assertFalse(frappe.has_permission("Revenue Budget Change Request", "read", self.requests[self.data.nile]))

	def test_a_request_for_a_budget_the_user_may_not_read(self):
		frappe.set_user(ONE_CUSTOMER)
		other = next(budget for budget in self.budgets if budget.customer == self.data.safa)
		with self.assertRaises(frappe.PermissionError):
			make_change(other, "Price Change", [dict(item_code="RB-ITEM-A", new_rate=30)], submit=False)

	def test_a_bulk_update_of_other_customers(self):
		for user in (ONE_CUSTOMER, ONE_GROUP):
			frappe.set_user(user)
			self.assertNotIn(self.bulk.name, self.names("Revenue Budget Bulk Update"), user)
			self.assertNotIn(self.data.safa, self.names("Revenue Budget Bulk Customer", "customer", "Revenue Budget Bulk Update"), user)
			self.assertFalse(frappe.has_permission("Revenue Budget Bulk Update", "read", self.bulk.name), user)
