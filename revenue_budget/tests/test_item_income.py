import csv
import os
import subprocess
import sys
import tempfile

import frappe
from frappe.tests.utils import FrappeTestCase

from revenue_budget import qa_export, readiness
from revenue_budget.revenue_budget.report.item_income_statement import item_income_statement
from revenue_budget.api.epm_v1 import read_approved_plan
from revenue_budget.item_income import grouped, statement
from revenue_budget.tests.utils import (
	SAMPLE_SHARES, SAMPLE_TOTALS, idle_power, make_budget, make_change, make_cost_plan, make_sample_sales,
	setup_cost_master_data, setup_master_data,
)

NAMES = {"RB-ITEM-A": "H0015", "RB-ITEM-B": "H1029", "RB Test Nile": "NILE", "RB Test Safa": "SAFA"}
# Rows of the joint benchmark (QA pack, PLAN basis) that this app owns.
BENCHMARK = {
	("ITEM_CUSTOMER", "H0015~NILE", "NET"): "70000.00", ("ITEM_CUSTOMER", "H0015~NILE", "RAW"): "-26600.00",
	("ITEM_CUSTOMER", "H0015~NILE", "PRE_ADMIN"): "22750.00", ("ITEM_CUSTOMER", "H1029~SAFA", "GROSS"): "33000.00",
	("ITEM_CUSTOMER", "H1029~SAFA", "RAW"): "-10714.29", ("ITEM_CUSTOMER", "H1029~SAFA", "PACK"): "-2571.43",
	("ITEM_CUSTOMER", "H1029~SAFA", "LABOR"): "-1885.71", ("ITEM_CUSTOMER", "H1029~SAFA", "POWER"): "-1285.71",
	("ITEM_CUSTOMER", "H1029~SAFA", "DEP"): "-685.71", ("ITEM_CUSTOMER", "H1029~SAFA", "COGS"): "-17142.85",
	("ITEM_CUSTOMER", "H1029~SAFA", "GROSS_PROFIT"): "12857.15", ("ITEM_CUSTOMER", "H1029~SAFA", "PRE_ADMIN"): "11357.15",
	("ITEM", "H0015", "COGS"): "-60000.00", ("ITEM", "H1029", "GROSS_PROFIT"): "30000.00", ("ITEM", "H1029", "PRE_ADMIN"): "25500.00",
	("CUSTOMER", "NILE", "RAW"): "-40885.71", ("CUSTOMER", "NILE", "COGS"): "-64857.15", ("CUSTOMER", "NILE", "PRE_ADMIN"): "36892.85",
	("CUSTOMER", "SAFA", "COGS"): "-35142.85", ("CUSTOMER", "SAFA", "PRE_ADMIN"): "21107.15",
	("COMPANY", "ALL", "QTY"): "8500.00", ("COMPANY", "ALL", "GROSS"): "180000.00", ("COMPANY", "ALL", "DISCOUNT"): "-10000.00",
	("COMPANY", "ALL", "NET"): "170000.00", ("COMPANY", "ALL", "COGS"): "-100000.00", ("COMPANY", "ALL", "GROSS_PROFIT"): "70000.00",
	("COMPANY", "ALL", "FREIGHT"): "-8000.00", ("COMPANY", "ALL", "COMMISSION"): "-4000.00", ("COMPANY", "ALL", "PRE_ADMIN"): "58000.00",
	("ORIGINAL_CC", "7101", "OPERATING_PROFIT"): "70000.00", ("ORIGINAL_CC", "3001", "OPERATING_PROFIT"): "-12000.00",
	("ORIGINAL_CC", "1001", "OPERATING_PROFIT"): "0.00", ("ORIGINAL_CC", "1001", "LABOR_EXPENSE"): "-11000.00",
	("ORIGINAL_CC", "1001", "LABOR_ABSORBED"): "11000.00", ("ORIGINAL_CC", "1001", "DEP_ABSORBED"): "4000.00",
	("STOCK", "H0015", "PRODUCTION"): "60000.00", ("STOCK", "H1029", "PRODUCTION"): "40000.00",
	("STOCK", "H0015", "CLOSING"): "0.00", ("STOCK", "H1029", "CLOSING_QTY"): "0.00",
}


class TestItemIncome(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.data = setup_cost_master_data(setup_master_data())

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def filters(self, **more):
		return {"company": self.data.company, "fiscal_year": self.data.fiscal_year, "budget_month": "January", **more}

	def test_export_matches_the_benchmark(self):
		make_sample_sales(self.data)
		make_cost_plan(self.data)
		rows = qa_export.observed(self.data.company, self.data.fiscal_year, "January", NAMES)
		found = {(view, member, metric): value for _month, _basis, view, member, metric, value in rows}
		self.assertEqual(len(found), len(rows))
		for key, expected in BENCHMARK.items():
			self.assertEqual(found.get(key), expected, key)
		# What finance owns is absent, not zero.
		self.assertFalse([key for key in found if key[2] in ("ADMIN", "OPERATING_PROFIT") and key[0] != "ORIGINAL_CC"])
		self.assertFalse([key for key in found if key[0] == "AFTER_CC"])
		pack = os.environ.get("RB_QA_PACK")
		if pack:
			self.check_against_pack(rows, pack)

	def check_against_pack(self, rows, pack):
		"""With RB_QA_PACK set to the QA folder, compare every exported key with the pack's expected.csv."""
		with open(os.path.join(pack, "expected.csv"), encoding="utf-8-sig") as handle:
			expected = {(r["view"], r["member"], r["metric"]): r["value"] for r in csv.DictReader(handle) if r["basis"] == "PLAN"}
		wrong = [(key, value, expected.get(key)) for _m, _b, *key, value in rows for key in [tuple(key)] if expected.get(key) != value]
		self.assertFalse(wrong)

	def test_report_views_and_missing_admin(self):
		make_sample_sales(self.data)
		make_cost_plan(self.data)
		columns, rows, message = item_income_statement.execute(self.filters())
		self.assertEqual(len(rows), 4)
		self.assertIsNone(message)
		row = next(r for r in rows if r["item_code"] == "RB-ITEM-B" and r["customer"] == self.data.safa)
		self.assertEqual((row["QTY"], row["NET"], row["COGS"], row["GROSS_PROFIT"], row["PRE_ADMIN"]), (1500, 30000, -17142.85, 12857.15, 11357.15))
		self.assertEqual((row["ADMIN"], row["OPERATING_PROFIT"]), ("Not available", "Not available"))
		_columns, company_rows, _message = item_income_statement.execute(self.filters(view="Company"))
		self.assertEqual((company_rows[0]["NET"], company_rows[0]["COGS"], company_rows[0]["PRE_ADMIN"]), (170000, -100000, 58000))
		self.assertIn("RAW", [column["fieldname"] for column in columns])

	def test_without_cost_plan_cost_is_unknown_not_zero(self):
		make_sample_sales(self.data)
		_columns, rows, message = item_income_statement.execute(self.filters(view="Company"))
		self.assertEqual((rows[0]["NET"], rows[0]["COGS"], rows[0]["GROSS_PROFIT"], rows[0]["PRE_ADMIN"]), (170000, None, None, None))
		self.assertIn("No approved cost plan", message)

	def test_readiness_review(self):
		make_sample_sales(self.data)
		before = readiness.review(self.data.company, self.data.fiscal_year, "January")
		self.assertFalse(before["ready"])
		self.assertIn("NO_COST_PLAN", [issue["code"] for issue in before["issues"]])
		make_cost_plan(self.data)
		after = readiness.review(self.data.company, self.data.fiscal_year, "January")
		self.assertTrue(after["ready"])
		self.assertEqual((after["totals"]["NET"], after["totals"]["PRE_ADMIN"]), (170000, 58000))

	# RB2: every pound of the postings reaches the profit once, whether or not a sale carries it
	def company_figures(self):
		"""The company's profit as the statement, the postings, the report and the export each give it."""
		data = self.data
		cells = grouped(statement(data.company, data.fiscal_year, "January"), "Company")[("ALL",)]
		postings = round(sum(
			row["signed_base_amount"] for row in read_approved_plan(data.company, "2027-01-01", "2027-01-31")["rows"] if row["layer"] == "POSTING"
		), 2)
		report = [row for row in item_income_statement.execute(self.filters(view="Company"))[1] if row.get("company")]
		export = {(r[2], r[3], r[4]): float(r[5]) for r in qa_export.observed(data.company, data.fiscal_year, "January", NAMES)}
		self.assertEqual(len(report), 1)
		return cells, postings, report[0], export

	def test_idle_capacity_is_a_period_expense_of_the_company(self):
		make_sample_sales(self.data)
		make_cost_plan(self.data, totals=idle_power())
		cells, postings, report, export = self.company_figures()
		self.assertEqual((cells["COGS"], cells["GROSS_PROFIT"], cells["PRE_ADMIN"]), (-100000, 70000, 57500))
		self.assertEqual((postings, report["PRE_ADMIN"], export["COMPANY", "ALL", "PRE_ADMIN"]), (57500, 57500, 57500))
		self.assertEqual((export["COMPANY", "ALL", "COGS"], export["ORIGINAL_CC", "1001", "OPERATING_PROFIT"]), (-100000, -500))
		# It stands on its own row with its center and reason, and no item or customer carries any of it.
		_columns, rows, _message = item_income_statement.execute(self.filters())
		own = [row for row in rows if not row.get("item_code") and not row.get("customer")]
		self.assertEqual([(row["PRE_ADMIN"], row["cost_center"]) for row in own], [(-500, self.data.factory)])
		self.assertIn("Idle capacity", own[0]["reason"])
		self.assertEqual(round(sum(row["PRE_ADMIN"] for row in rows), 2), 57500)
		self.assertEqual(round(sum(row["PRE_ADMIN"] for row in rows if row not in own), 2), 58000)
		for view in ("Item", "Customer"):
			_columns, rows, _message = item_income_statement.execute(self.filters(view=view))
			self.assertEqual((round(sum(row["PRE_ADMIN"] for row in rows), 2), len(rows)), (57500, 3))

	def selling_case(self, linked):
		"""Sales 10,000, cost of goods sold 6,000 and freight 1,000, of which `linked` belongs to the sale."""
		make_budget(self.data, items=[dict(sales_row_id="SALE-01", item_code="RB-ITEM-A", planned_qty=500, planned_rate=20)])
		totals = [SAMPLE_TOTALS[0], ["FREIGHT", "F-1", "RB Freight - RBTA", "3001", "3001", "FREIGHT", "SELLING", 1000, 1000 - linked, "Standing carrier contract", "Period expense"]]
		shares = [SAMPLE_SHARES[0]]
		if linked:
			shares.append(["F-1", "FREIGHT", "RB-ITEM-A", linked, "Nos", "DIRECT_SALE", 500, "7101", "SALE-01", "RB Test Nile", "LOCAL"])
		make_cost_plan(self.data, totals=totals, shares=shares, materials={"RB-ITEM-A": (12, 0)})

	def test_retained_selling_cost_reaches_the_company_once(self):
		for linked, attributed in ((800, 3200), (0, 4000)):
			self.selling_case(linked)
			cells, postings, report, export = self.company_figures()
			self.assertEqual((cells["PRE_ADMIN"], postings, report["PRE_ADMIN"], export["COMPANY", "ALL", "PRE_ADMIN"]), (3000, 3000, 3000, 3000))
			self.assertEqual((cells["NET"], cells["COGS"], cells["FREIGHT"]), (10000, -6000, -1000))
			_columns, rows, _message = item_income_statement.execute(self.filters())
			self.assertEqual([row["PRE_ADMIN"] for row in rows if row.get("customer")], [attributed])
			self.assertEqual([row["PRE_ADMIN"] for row in rows if not row.get("customer")], [linked - 1000])
			frappe.db.rollback()

	def test_a_changed_sale_hides_the_profit_until_the_cost_plan_is_revised(self):
		from revenue_budget.revenue_budget.doctype.item_cost_plan.item_cost_plan import create_revision

		budgets = make_sample_sales(self.data)
		plan = make_cost_plan(self.data)
		make_change(budgets[0], "Price Change", [dict(item_code="RB-ITEM-A", new_rate=25)])
		cells, _postings, report, export = self.company_figures()
		# New sales with last week's cost is not a profit: the sales stay, every cost and profit is withheld.
		self.assertEqual(cells["NET"], 184000)
		for source in (cells, report):
			self.assertEqual((source["COGS"], source["GROSS_PROFIT"], source["PRE_ADMIN"]), (None, None, None))
		self.assertFalse([key for key in export if key[2] in ("COGS", "GROSS_PROFIT", "PRE_ADMIN", "OPERATING_PROFIT", "RAW", "FREIGHT")])
		_columns, _rows, message = item_income_statement.execute(self.filters())
		self.assertIn(plan.name, message)
		self.assertFalse(readiness.review(self.data.company, self.data.fiscal_year, "January")["ready"])
		frappe.get_doc("Item Cost Plan", create_revision(plan.name, "Price of the first item changed")).submit()
		cells, postings, report, export = self.company_figures()
		self.assertEqual((cells["PRE_ADMIN"], postings, report["PRE_ADMIN"], export["COMPANY", "ALL", "PRE_ADMIN"]), (72000, 72000, 72000, 72000))

	def test_summary_separates_net_after_discount_from_final_net(self):
		"""100 at 100 less 10%, exchange rate 2, 5 returned: 18,000, then 900, then 17,100 before any agreement discount."""
		from revenue_budget.revenue_budget.report.revenue_budget_summary import revenue_budget_summary

		if not frappe.db.exists("Currency", "USD"):
			frappe.get_doc({"doctype": "Currency", "currency_name": "USD", "enabled": 1}).insert(ignore_permissions=True)
		budget = make_budget(
			self.data, currency="USD", exchange_rate=2, is_export=1,
			items=[dict(item_code="RB-ITEM-A", planned_qty=100, planned_rate=100, planned_discount_percentage=10, planned_return_quantity=5)],
		)
		columns, rows = revenue_budget_summary.execute({"company": self.data.company, "fiscal_year": self.data.fiscal_year})
		row = next(row for row in rows if row.budget == budget.name)
		self.assertEqual((row.planned_net_revenue_base, row.return_base, row.planned_final_net_revenue_base), (18000, 900, 17100))
		self.assertEqual((row.planned_net_revenue, row.planned_return_amount, row.planned_final_net_revenue), (9000, 450, 8550))
		self.assertEqual((row.currency, row.base_currency), ("USD", "EGP"))
		labels = {column["fieldname"]: column["label"] for column in columns}
		self.assertNotEqual(labels["planned_net_revenue_base"], labels["planned_final_net_revenue_base"])
