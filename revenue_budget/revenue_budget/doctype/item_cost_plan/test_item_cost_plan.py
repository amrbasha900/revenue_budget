import copy
import json

import frappe
from frappe.tests.utils import FrappeTestCase

from revenue_budget.tests.utils import (
	SAMPLE_SHARES, SAMPLE_TOTALS, ensure_item, ensure_price_list, ensure_user, make_bom, make_budget, make_change,
	make_cost_plan, make_sample_sales, set_price, setup_cost_master_data, setup_master_data,
)

CHECKER = "rb.cost.checker@example.com"


class TestItemCostPlan(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.data = setup_cost_master_data(setup_master_data())
		ensure_user(CHECKER, ("Accounts Manager", "Accounts User"))
		frappe.db.commit()  # nosemgrep: shared user

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def items(self, plan):
		return {row.item_code: row for row in plan.items}

	def test_rb06_sample_gives_the_agreed_costs(self):
		make_sample_sales(self.data)
		plan = make_cost_plan(self.data)
		self.assertEqual((len(plan.totals), len(plan.shares)), (5, 14))
		self.assertEqual(sum(row.amount for row in plan.shares), 34000)
		self.assertEqual((plan.total_conversion, plan.total_selling, plan.total_cogs), (22000, 12000, 100000))
		items = self.items(plan)
		self.assertEqual((items["RB-ITEM-A"].production_value, items["RB-ITEM-A"].cogs, items["RB-ITEM-A"].closing_value), (60000, 60000, 0))
		self.assertEqual((items["RB-ITEM-B"].production_value, items["RB-ITEM-B"].cogs, items["RB-ITEM-B"].closing_qty), (40000, 40000, 0))
		parts = {key: value["cogs"] for key, value in json.loads(items["RB-ITEM-B"].components).items()}
		self.assertEqual(parts, {"RAW": 25000, "PACK": 6000, "LABOR": 4400, "POWER": 3000, "DEP": 1600})
		self.assertEqual((plan.plan_status, plan.name), ("Active", "ICP-RBTA-2027-01-V1"))
		# The short cost center numbers of the file were resolved to this company's full ids.
		self.assertEqual(plan.totals[0].original_cost_center, self.data.factory)

	def test_rb06_one_cent_short_or_over_is_refused(self):
		make_sample_sales(self.data)
		for delta in (-0.01, 0.01):
			shares = copy.deepcopy(SAMPLE_SHARES)
			shares[1][3] += delta
			with self.assertRaisesRegex(frappe.ValidationError, "difference"):
				make_cost_plan(self.data, shares=shares, submit=False)
			frappe.db.rollback()
			make_sample_sales(self.data)
		# A cent short in one origin and a cent over in another keeps the month total, and is still refused.
		shares = copy.deepcopy(SAMPLE_SHARES)
		shares[1][3] -= 0.01
		shares[3][3] += 0.01
		with self.assertRaises(frappe.ValidationError) as caught:
			make_cost_plan(self.data, shares=shares, submit=False)
		self.assertEqual(str(caught.exception).count("a difference of"), 2)

	def test_rb06_orphan_duplicate_and_retained(self):
		make_sample_sales(self.data)
		orphan = copy.deepcopy(SAMPLE_SHARES) + [["X-1", "NO-SUCH", "RB-ITEM-A", 5, "Nos", "", "", "", "", "", ""]]
		with self.assertRaisesRegex(frappe.ValidationError, "orphan"):
			make_cost_plan(self.data, shares=orphan, submit=False)
		frappe.db.rollback()
		make_sample_sales(self.data)
		duplicate = copy.deepcopy(SAMPLE_SHARES)
		duplicate[2][0] = "LABOR-1"
		with self.assertRaisesRegex(frappe.ValidationError, "Repeated share id"):
			make_cost_plan(self.data, shares=duplicate, submit=False)
		frappe.db.rollback()
		make_sample_sales(self.data)
		totals = copy.deepcopy(SAMPLE_TOTALS)
		totals[2][7], totals[2][8] = 7500, 500
		with self.assertRaisesRegex(frappe.ValidationError, "reason and a destination"):
			make_cost_plan(self.data, totals=totals, submit=False)
		frappe.db.rollback()
		make_sample_sales(self.data)
		for unknown in ("Somewhere else", "Inventory"):
			totals[2][9], totals[2][10] = "Idle capacity approved by finance", unknown
			with self.assertRaisesRegex(frappe.ValidationError, "retained_destination"):
				make_cost_plan(self.data, totals=totals, submit=False)
			frappe.db.rollback()
			make_sample_sales(self.data)
		totals[2][10] = "PERIOD_EXPENSE"
		plan = make_cost_plan(self.data, totals=totals)
		self.assertEqual((plan.total_conversion, plan.total_retained, plan.total_cogs), (22500, 500, 100000))

	def test_rb06_same_file_in_another_order_changes_nothing(self):
		make_sample_sales(self.data)
		plan = make_cost_plan(self.data, submit=False)
		before = (plan.file_hash, plan.fingerprint, len(plan.shares))
		shuffled = [SAMPLE_SHARES[0], *reversed(SAMPLE_SHARES[1:])]
		result = plan.load_tables([SAMPLE_TOTALS[0], *reversed(SAMPLE_TOTALS[1:])], shuffled)
		self.assertTrue(result["unchanged"])
		self.assertEqual((plan.file_hash, plan.fingerprint, len(plan.shares)), before)
		self.assertEqual(sum(row.amount for row in plan.shares), 34000)

	def test_share_without_a_quantity_basis_leaves_production_to_the_plan(self):
		"""An empty basis stays empty: it must not turn into GOOD_OUTPUT with a quantity of zero."""
		make_sample_sales(self.data)
		shares = copy.deepcopy(SAMPLE_SHARES)
		for row in shares[1:]:
			if row[2] == "RB-ITEM-B" and row[5] == "GOOD_OUTPUT":
				row[5] = row[6] = ""
		plan = make_cost_plan(self.data, shares=shares, submit=False)
		plan = frappe.get_doc("Item Cost Plan", plan.name)
		self.assertEqual({row.quantity_basis or "" for row in plan.shares if row.item_code == "RB-ITEM-B" and not row.sales_row_id}, {""})
		items = self.items(plan)
		self.assertEqual((items["RB-ITEM-A"].production_qty, items["RB-ITEM-A"].production_qty_source), (5000, "Cost file"))
		# 3,500 sold, no opening and no target closing.
		self.assertEqual((items["RB-ITEM-B"].production_qty, items["RB-ITEM-B"].cogs, items["RB-ITEM-B"].exception or ""), (3500, 40000, ""))
		self.assertTrue(plan.load_tables(SAMPLE_TOTALS, shares)["unchanged"])
		self.assertEqual(plan.issues_count, 0)

	def test_rb07_moving_average_with_opening_stock(self):
		"""Opening 100 at 8, 100 produced at 12, 150 sold at the average: cost 1,500, closing 500."""
		make_budget(self.data, items=[dict(item_code="RB-ITEM-C", planned_qty=150, planned_rate=30)])
		plan = frappe.new_doc("Item Cost Plan")
		plan.update({"company": self.data.company, "fiscal_year": self.data.fiscal_year, "budget_month": "January"})
		plan.append("items", {
			"item_code": "RB-ITEM-C", "material_source": "Manual", "raw_unit_cost": 12, "material_reason": "Supplier quote",
			"opening_qty": 100, "opening_value": 800, "production_qty": 100, "production_qty_source": "Manual",
		})
		plan.insert()
		row = plan.items[0]
		self.assertEqual((row.cogs, row.closing_value, row.closing_qty, row.unit_cost), (1500, 500, 50, 10))
		parts = json.loads(row.components)
		self.assertEqual((parts["OPENING"]["cogs"], parts["RAW"]["cogs"]), (600, 900))

	def test_rb07_production_without_sales_and_sales_without_production(self):
		make_budget(self.data, items=[dict(item_code="RB-ITEM-C", planned_qty=10, planned_rate=30)])
		plan = frappe.new_doc("Item Cost Plan")
		plan.update({"company": self.data.company, "fiscal_year": self.data.fiscal_year, "budget_month": "January"})
		plan.append("items", {"item_code": "RB-ITEM-D", "raw_unit_cost": 5, "production_qty": 40, "production_qty_source": "Manual", "material_reason": "Quote"})
		plan.append("items", {"item_code": "RB-ITEM-C", "raw_unit_cost": 5, "production_qty": 4, "production_qty_source": "Manual", "material_reason": "Quote"})
		plan.insert()
		items = self.items(plan)
		# Produced and not sold stays in stock at its cost.
		self.assertEqual((items["RB-ITEM-D"].cogs, items["RB-ITEM-D"].closing_value, items["RB-ITEM-D"].closing_qty), (0, 200, 40))
		# Sold beyond what exists is an exception, never a silent zero.
		self.assertIn("exceed", items["RB-ITEM-C"].exception)
		self.assertEqual(plan.issues_count, 1)
		frappe.db.set_single_value("Revenue Budget Settings", "allow_cost_plan_self_approval", 1)
		with self.assertRaisesRegex(frappe.ValidationError, "exceptions"):
			plan.submit()

	def test_next_month_opens_with_last_month_closing(self):
		data = self.data
		make_budget(data, month="January", items=[dict(item_code="RB-ITEM-C", planned_qty=60, planned_rate=30)])
		make_budget(data, month="February", items=[dict(item_code="RB-ITEM-C", planned_qty=70, planned_rate=30)])
		frappe.db.set_single_value("Revenue Budget Settings", "allow_cost_plan_self_approval", 1)

		def plan_for(month, **row):
			plan = frappe.new_doc("Item Cost Plan")
			plan.update({"company": data.company, "fiscal_year": data.fiscal_year, "budget_month": month})
			plan.append("items", {"item_code": "RB-ITEM-C", "material_reason": "Quote", **row})
			plan.insert()
			return plan

		january = plan_for("January", raw_unit_cost=5, production_qty=100, production_qty_source="Manual")
		self.assertEqual((january.items[0].cogs, january.items[0].closing_qty, january.items[0].closing_value), (300, 40, 200))
		january.submit()
		february = plan_for("February", raw_unit_cost=6)
		row = february.items[0]
		# Opening comes from January's closing; only the missing 30 units are produced.
		self.assertEqual((row.opening_qty, row.opening_value, row.opening_source), (40, 200, january.name))
		self.assertEqual((row.production_qty, row.cogs, row.closing_qty, row.closing_value), (30, 380, 0, 0))
		self.assertEqual(json.loads(row.components)["RAW"], {"opening": 200, "production": 180, "cogs": 380, "closing": 0})

	def test_maker_checker_and_single_active_revision(self):
		make_sample_sales(self.data)
		plan = make_cost_plan(self.data, submit=False)
		frappe.db.set_single_value("Revenue Budget Settings", "allow_cost_plan_self_approval", 0)
		with self.assertRaisesRegex(frappe.ValidationError, "other than its preparer"):
			frappe.get_doc("Item Cost Plan", plan.name).submit()
		frappe.set_user(CHECKER)
		approved = frappe.get_doc("Item Cost Plan", plan.name)
		approved.submit()
		self.assertEqual((approved.plan_status, approved.approved_by), ("Active", CHECKER))
		frappe.set_user("Administrator")
		with self.assertRaises(frappe.ValidationError):
			make_cost_plan(self.data, submit=False)
		from revenue_budget.revenue_budget.doctype.item_cost_plan.item_cost_plan import create_revision

		with self.assertRaises(frappe.ValidationError):
			frappe.get_doc("Item Cost Plan", create_revision(approved.name, "")).save()
		frappe.db.rollback()

	def test_revision_replaces_the_active_plan(self):
		from revenue_budget.revenue_budget.doctype.item_cost_plan.item_cost_plan import create_revision

		make_sample_sales(self.data)
		first = make_cost_plan(self.data)
		revision = frappe.get_doc("Item Cost Plan", create_revision(first.name, "Power tariff changed"))
		self.assertEqual((revision.revision_no, revision.supersedes, revision.docstatus), (2, first.name, 0))
		revision.submit()
		self.assertEqual(frappe.db.get_value("Item Cost Plan", first.name, ["plan_status", "superseded_by"]), ("Superseded", revision.name))
		self.assertEqual(frappe.db.count("Item Cost Plan", {"company": self.data.company, "budget_month": "January", "plan_status": "Active"}), 1)
		with self.assertRaises(frappe.ValidationError):
			revision.cancel()

	def test_share_must_point_at_an_approved_sales_line(self):
		budgets = make_sample_sales(self.data)
		make_change(budgets[0], "Remove Item", [dict(item_code="RB-ITEM-B")])
		with self.assertRaisesRegex(frappe.ValidationError, "No approved sales line"):
			make_cost_plan(self.data, submit=False)

	# ---- material prices from the price list
	def priced_plan(self, prices):
		"""RB-ITEM-E sells 100 units; its BOM for 10 units takes 20 of RB-MAT-X and 10 of the packing RB-MAT-Y."""
		if not frappe.db.exists("Item Group", "RB Packing"):
			root = frappe.db.get_value("Item Group", {"parent_item_group": ["in", ["", None]]}, "name")
			frappe.get_doc({"doctype": "Item Group", "item_group_name": "RB Packing", "parent_item_group": root}).insert(ignore_permissions=True)
		for code, group in (("RB-ITEM-E", None), ("RB-MAT-X", None), ("RB-MAT-Y", "RB Packing")):
			ensure_item(code, group)
		frappe.db.set_value("Item", "RB-MAT-Y", "item_group", "RB Packing")
		ensure_price_list("RB Budget Materials")
		for item_code, rate in prices.items():
			set_price("RB Budget Materials", item_code, rate)
		make_bom("RB-ITEM-E", [("RB-MAT-X", 20, 3), ("RB-MAT-Y", 10, 1)], quantity=10)
		frappe.db.set_single_value("Revenue Budget Settings", {"material_price_list": "RB Budget Materials", "packing_item_group": "RB Packing"})
		make_budget(self.data, items=[dict(item_code="RB-ITEM-E", planned_qty=100, planned_rate=40)])
		plan = frappe.new_doc("Item Cost Plan")
		plan.update({"company": self.data.company, "fiscal_year": self.data.fiscal_year, "budget_month": "January"})
		return plan.insert()

	def test_materials_are_priced_from_the_settings_price_list(self):
		plan = self.priced_plan({"RB-MAT-X": 5, "RB-MAT-Y": 1.5})
		row = plan.items[0]
		self.assertEqual((plan.material_price_list, str(plan.price_date)), ("RB Budget Materials", "2027-01-01"))
		self.assertEqual((row.item_code, row.material_source, row.exception or ""), ("RB-ITEM-E", "Price List", ""))
		# 2 raw at 5 and 1 packing at 1.5 for each unit, not the BOM's own 3 and 1.
		self.assertEqual((row.raw_unit_cost, row.pack_unit_cost, row.cogs), (10, 1.5, 1150))
		parts = {key: value["cogs"] for key, value in json.loads(row.components).items()}
		self.assertEqual(parts, {"RAW": 1000, "PACK": 150})
		# The same item priced from its BOM keeps the BOM's saved amounts.
		row.material_source = "BOM"
		plan.save()
		self.assertEqual((plan.items[0].raw_unit_cost, plan.items[0].pack_unit_cost), (6, 1))

	def test_material_without_a_price_blocks_approval(self):
		plan = self.priced_plan({"RB-MAT-X": 5})
		row = plan.items[0]
		self.assertIn("RB-MAT-Y", row.exception)
		self.assertEqual((row.raw_unit_cost, row.pack_unit_cost), (0, 0))
		frappe.db.set_single_value("Revenue Budget Settings", "allow_cost_plan_self_approval", 1)
		with self.assertRaises(frappe.ValidationError):
			plan.submit()

	def test_plan_without_a_price_list_keeps_manual_costs(self):
		frappe.db.set_single_value("Revenue Budget Settings", "material_price_list", None)
		make_budget(self.data, items=[dict(item_code="RB-ITEM-C", planned_qty=10, planned_rate=30)])
		plan = frappe.new_doc("Item Cost Plan")
		plan.update({"company": self.data.company, "fiscal_year": self.data.fiscal_year, "budget_month": "January"})
		plan.append("items", {"item_code": "RB-ITEM-C", "material_source": "Price List"})
		plan.insert()
		self.assertIsNone(plan.material_price_list)
		self.assertIn("Choose a material price list", plan.items[0].exception)

	def test_each_company_uses_its_own_price_list_and_groups(self):
		"""Two companies make the same item: each prices and classifies its materials from its own row."""
		first = self.priced_plan({"RB-MAT-X": 5, "RB-MAT-Y": 1.5})
		ensure_price_list("RB Materials B")
		set_price("RB Materials B", "RB-MAT-X", 7)
		set_price("RB Materials B", "RB-MAT-Y", 2)
		root = frappe.db.get_value("Item Group", {"parent_item_group": ["in", ["", None]]}, "name")
		for group in ("RB Packing B", "RB Raw B"):
			frappe.get_doc({"doctype": "Item Group", "item_group_name": group, "parent_item_group": root}).insert(ignore_permissions=True)
		frappe.db.set_value("Item", "RB-MAT-X", "item_group", "RB Packing B")
		settings = frappe.get_doc("Revenue Budget Settings")
		settings.append("companies", {
			"company": self.data.company_b, "material_price_list": "RB Materials B",
			"raw_material_item_group": "RB Raw B", "packing_item_group": "RB Packing B",
		})
		settings.save()

		make_budget(self.data, company=self.data.company_b, customer_category=self.data.category_b,
			items=[dict(item_code="RB-ITEM-E", planned_qty=100, planned_rate=40)])
		plan = frappe.new_doc("Item Cost Plan")
		plan.update({"company": self.data.company_b, "fiscal_year": self.data.fiscal_year, "budget_month": "January"})
		frappe.clear_messages()
		plan.insert()
		self.assertEqual(plan.material_price_list, "RB Materials B")
		# RB-MAT-X (2 at 7) is packing in company B; RB-MAT-Y (1 at 2) is in neither group, so it stays raw with a warning.
		self.assertEqual((plan.items[0].raw_unit_cost, plan.items[0].pack_unit_cost), (2, 14))
		warnings = [text for text in map(str, frappe.get_message_log()) if "outside the raw materials" in text]
		self.assertEqual(len(warnings), 1)
		self.assertIn("RB-MAT-Y", warnings[0])
		self.assertNotIn("RB-MAT-X", warnings[0])

		# Company A has no row, so it keeps the general defaults.
		first.save()
		self.assertEqual(first.material_price_list, "RB Budget Materials")
		self.assertEqual((first.items[0].raw_unit_cost, first.items[0].pack_unit_cost), (10, 1.5))
