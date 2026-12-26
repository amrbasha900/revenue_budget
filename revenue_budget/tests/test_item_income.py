import csv
import os
import subprocess
import sys
import tempfile

import frappe
from frappe.tests.utils import FrappeTestCase

from revenue_budget import qa_export, readiness
from revenue_budget.revenue_budget.report.item_income_statement import item_income_statement
from revenue_budget.tests.utils import make_cost_plan, make_sample_sales, setup_cost_master_data, setup_master_data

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
