import copy

import frappe
from frappe.tests.utils import FrappeTestCase

from revenue_budget.api.epm_v1 import ROW_FIELDS, read_approved_plan
from revenue_budget.tests.utils import (
	ROLES_SALES, SAMPLE_SHARES, ensure_user, idle_power, make_change, make_cost_plan, make_sample_sales,
	setup_cost_master_data, setup_master_data,
)

NILE_ONLY = "rb.reader.nile@example.com"
START, END = "2027-01-01", "2027-01-31"


class TestReadApprovedPlan(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.data = setup_cost_master_data(setup_master_data())
		ensure_user(NILE_ONLY, (*ROLES_SALES, "Accounts User"))
		if not frappe.db.exists("User Permission", {"user": NILE_ONLY, "allow": "Customer", "for_value": cls.data.nile}):
			frappe.get_doc({"doctype": "User Permission", "user": NILE_ONLY, "allow": "Customer", "for_value": cls.data.nile, "apply_to_all_doctypes": 1}).insert(ignore_permissions=True)
		frappe.db.commit()  # nosemgrep: shared user

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def read(self, **kwargs):
		return read_approved_plan(self.data.company, START, END, **kwargs)

	def total(self, result, layer, **match):
		return round(sum(
			row["signed_base_amount"] or 0 for row in result["rows"]
			if row["layer"] == layer and all(row[field] == value for field, value in match.items())
		), 2)

	def test_sales_only_read_before_the_cost_plan(self):
		make_sample_sales(self.data)
		result = self.read()
		self.assertEqual((result["schema_version"], result["currency"], result["precision"]), ("epm.v1", "EGP", 2))
		self.assertEqual(result["status"], "PARTIAL")
		self.assertEqual([issue["code"] for issue in result["issues"]], ["NO_COST_PLAN"])
		self.assertEqual(self.total(result, "POSTING", event="SALES_GROSS"), 180000)
		self.assertEqual(self.total(result, "POSTING", event="LINE_DISCOUNT"), -10000)
		self.assertEqual(self.total(result, "POSTING"), 170000)
		self.assertEqual(sum(row["qty"] for row in result["rows"] if row["event"] == "SALES_QTY"), 8500)
		self.assertTrue(all(set(row) == set(ROW_FIELDS) for row in result["rows"]))
		gross = next(row for row in result["rows"] if row["event"] == "SALES_GROSS" and row["sales_row_id"] == "SALE-01")
		self.assertEqual((gross["account"], gross["original_cost_center"], gross["sales_channel"]), (self.data.income_account, self.data.product_line, "Local"))

	def test_january_sample_matches_the_joint_plan(self):
		make_sample_sales(self.data)
		plan = make_cost_plan(self.data)
		result = self.read()
		self.assertEqual((result["status"], result["issues"]), ("COMPLETE", []))
		data = self.data
		# ORIGINAL view: postings only, by their own cost center.
		self.assertEqual(self.total(result, "POSTING", original_cost_center=data.product_line), 70000)
		self.assertEqual(self.total(result, "POSTING", original_cost_center=data.selling), -12000)
		self.assertEqual(self.total(result, "POSTING", original_cost_center=data.factory), 0)
		self.assertEqual(self.total(result, "POSTING", statement_line="LABOR_EXPENSE"), -11000)
		self.assertEqual(self.total(result, "POSTING", statement_line="LABOR_ABSORBED"), 11000)
		self.assertEqual(self.total(result, "POSTING", event="COGS"), -100000)
		self.assertEqual(self.total(result, "POSTING"), 58000)
		# Attribution and components explain the postings and equal them.
		self.assertEqual(self.total(result, "ATTRIBUTION", event="COGS_SALE"), -100000)
		self.assertEqual(self.total(result, "COMPONENT"), -100000)
		self.assertEqual(self.total(result, "ATTRIBUTION", event="SELLING_SHARE"), -12000)
		self.assertEqual(self.total(result, "ATTRIBUTION", event="SELLING_SHARE", receiving_cost_center=data.product_line), -12000)
		for statement_line, expected in (("RAW", -63000), ("PACK", -15000), ("LABOR", -11000), ("POWER", -7000), ("DEP", -4000)):
			self.assertEqual(self.total(result, "COMPONENT", statement_line=statement_line), expected)
		# One cell of the benchmark: item B for Safa, where the cents are decided by the largest remainder.
		cell = dict(item_code="RB-ITEM-B", customer=data.safa)
		self.assertEqual(self.total(result, "COMPONENT", statement_line="RAW", **cell), -10714.29)
		self.assertEqual(self.total(result, "COMPONENT", statement_line="LABOR", **cell), -1885.71)
		self.assertEqual(self.total(result, "ATTRIBUTION", event="COGS_SALE", **cell), -17142.85)
		self.assertEqual(self.total(result, "ATTRIBUTION", statement_line="FREIGHT", **cell), -1000)
		# Keys are unique, and every child points at a row of this read.
		keys = [row["source_key"] for row in result["rows"]]
		self.assertEqual(len(keys), len(set(keys)))
		self.assertTrue({row["parent_key"] for row in result["rows"] if row["parent_key"]} <= set(keys))
		self.assertEqual(result["manifest"]["months"][0]["cost"]["name"], plan.name)
		# Money never sits on a driver row.
		self.assertFalse([row for row in result["rows"] if row["layer"] == "DRIVER" and row["signed_base_amount"]])

	def test_retained_amount_explains_the_posting_and_is_not_added_to_it(self):
		make_sample_sales(self.data)
		make_cost_plan(self.data, totals=idle_power())
		result = self.read()
		self.assertEqual((result["status"], self.total(result, "POSTING")), ("COMPLETE", 57500))
		self.assertEqual(self.total(result, "POSTING", original_cost_center=self.data.factory), -500)
		self.assertEqual(self.total(result, "POSTING", event="COGS"), -100000)
		retained = [row for row in result["rows"] if row["event"] == "RETAINED"]
		self.assertEqual([(row["signed_base_amount"], row["receiving_cost_center"], row["coverage"]) for row in retained], [(-500, self.data.factory, "RETAINED")])
		# What the sales carry plus what stays with the period is the postings, for every origin.
		for root in {row["root_key"] for row in result["rows"] if row["event"] == "FACTORY_EXPENSE"}:
			net = round(sum(row["signed_base_amount"] for row in result["rows"] if row["layer"] == "POSTING" and row["root_key"] == root), 2)
			self.assertEqual(net, round(sum(row["signed_base_amount"] for row in retained if row["root_key"] == root), 2))

	def test_rb09_fingerprint_follows_the_plan_not_the_order_or_language(self):
		make_sample_sales(self.data)
		make_cost_plan(self.data)
		first = self.read()
		frappe.local.lang = "ar"
		again = self.read()
		frappe.local.lang = "en"
		self.assertEqual(first["fingerprint"], again["fingerprint"])
		self.assertEqual(first["fingerprint"], self.read(manifest=first["manifest"])["fingerprint"])
		frappe.db.rollback()

		# Same month total, customer shares swapped: the fingerprint must change.
		make_sample_sales(self.data)
		shares = copy.deepcopy(SAMPLE_SHARES)
		shares[7][3], shares[8][3] = 3000, 2000
		make_cost_plan(self.data, shares=shares)
		swapped = self.read()
		self.assertEqual(self.total(swapped, "POSTING"), 58000)
		self.assertNotEqual(first["fingerprint"], swapped["fingerprint"])

	def test_rb09_manifest_is_checked_and_never_falls_back_to_latest(self):
		budgets = make_sample_sales(self.data)
		make_cost_plan(self.data)
		preview = self.read()
		self.assertEqual(self.read(manifest=preview["manifest"])["status"], "COMPLETE")
		make_change(budgets[0], "Price Change", [dict(item_code="RB-ITEM-A", new_rate=25)])
		stale = self.read(manifest=preview["manifest"])
		self.assertEqual((stale["status"], stale["rows"]), ("MANIFEST_MISMATCH", []))
		self.assertTrue(any(budgets[0].name in issue["message"] for issue in stale["issues"]))
		# Without a manifest the new revision is read, and the cost plan is flagged for review.
		fresh = self.read()
		self.assertIn("COST_PLAN_STALE", [issue["code"] for issue in fresh["issues"]])
		self.assertEqual(fresh["status"], "PARTIAL")
		self.assertNotEqual(fresh["fingerprint"], preview["fingerprint"])

	def test_rb09_cancelled_source_and_partial_scope(self):
		budgets = make_sample_sales(self.data)
		make_cost_plan(self.data)
		frappe.set_user(NILE_ONLY)
		with self.assertRaises(frappe.PermissionError):
			self.read()
		frappe.set_user("Administrator")
		preview = self.read()
		make_change(budgets[1], "Cancel Budget")
		after = self.read(manifest=preview["manifest"])
		self.assertEqual(after["status"], "MANIFEST_MISMATCH")
		self.assertEqual(self.total(self.read(), "POSTING", event="SALES_GROSS"), 115500)

	def test_rb10_reading_writes_nothing(self):
		make_sample_sales(self.data)
		make_cost_plan(self.data)
		tables = ("GL Entry", "Stock Ledger Entry", "Journal Entry", "Customer Revenue Budget", "Item Cost Plan", "Revenue Budget Series")
		before = {doctype: (frappe.db.count(doctype), frappe.db.get_value(doctype, {}, "max(modified)")) for doctype in tables}
		for _attempt in range(2):
			self.read()
		after = {doctype: (frappe.db.count(doctype), frappe.db.get_value(doctype, {}, "max(modified)")) for doctype in tables}
		self.assertEqual(before, after)

	def test_whole_months_and_gaps(self):
		make_sample_sales(self.data)
		with self.assertRaises(frappe.ValidationError):
			read_approved_plan(self.data.company, "2027-01-02", END)
		result = read_approved_plan(self.data.company, START, "2027-02-28")
		self.assertEqual(len(result["manifest"]["months"]), 2)
		self.assertIn(("NO_APPROVED_SALES", "2027-02-01"), [(issue["code"], issue["period_start"]) for issue in result["issues"]])
		self.assertEqual(read_approved_plan(self.data.company, "2027-03-01", "2027-03-31")["status"], "EMPTY")
