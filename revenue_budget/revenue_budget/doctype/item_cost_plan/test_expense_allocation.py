import copy
import io

import frappe
from frappe.tests.utils import FrappeTestCase

from revenue_budget import cost_file
from revenue_budget.api.epm_v1 import ROW_FIELDS, read_approved_plan
from revenue_budget.revenue_budget.doctype.item_cost_plan.item_cost_plan import create_revision, download_template
from revenue_budget.tests.utils import (
	SAMPLE_SHARES, SAMPLE_TOTALS, ensure_account, ensure_cost_center, ensure_item, item_default, make_budget, make_change, make_cost_plan,
	make_sample_sales, setup_cost_master_data, setup_master_data,
)

A, B = "RB-ITEM-A", "RB-ITEM-B"
NO_SHARES = [SAMPLE_SHARES[0]]
# Production of the sample is 5,000 of A and 3,500 of B, all of it sold.
HOURS = [["item_code", "labour_hours", "machine_hours"], [A, 440, 300], [B, 220, 200]]


def totals_with(**bases):
	"""The sample totals with a basis on some lines: LABOR=..., POWER=..., and so on."""
	rows = [[*row, ""] for row in copy.deepcopy(SAMPLE_TOTALS)]
	rows[0][-1] = "allocation_basis"
	for row in rows[1:]:
		row[-1] = bases.get(row[0], "")
	return rows


def shares_without(*lines):
	return [row for row in copy.deepcopy(SAMPLE_SHARES) if row[1] not in lines]


class TestExpenseAllocation(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.data = setup_cost_master_data(setup_master_data())

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def draft(self, totals, shares=NO_SHARES, items=None, **options):
		"""A saved draft of the sample month, read back from the database."""
		plan = make_cost_plan(self.data, submit=False, **options)
		plan.load_tables(totals, shares, items)
		return frappe.get_doc("Item Cost Plan", plan.name)

	def approve(self, plan):
		frappe.db.set_single_value("Revenue Budget Settings", "allow_cost_plan_self_approval", 1)
		plan = frappe.get_doc("Item Cost Plan", plan.name)
		plan.submit()
		return plan

	def amounts(self, plan, line_id):
		return {row.sales_row_id or row.item_code: row.amount for row in plan.shares if row.source_line_id == line_id}

	def problem(self, plan, line_id):
		return next(row.exception for row in plan.totals if row.line_id == line_id) or ""

	# ---- the factors
	def test_each_factory_basis(self):
		make_sample_sales(self.data)
		plan = self.draft(
			totals_with(LABOR="Labour Hours", POWER="machine_hours", DEPRECIATION="Production Quantity"),
			shares_without("LABOR", "POWER", "DEPRECIATION"), HOURS,
		)
		self.assertEqual(self.amounts(plan, "LABOR"), {A: 7333.33, B: 3666.67})  # 11,000 by 440 and 220
		self.assertEqual(self.amounts(plan, "POWER"), {A: 4200, B: 2800})  # 7,000 by 300 and 200
		self.assertEqual(self.amounts(plan, "DEPRECIATION"), {A: 2352.94, B: 1647.06})  # 4,000 by 5,000 and 3,500
		self.assertEqual(plan.issues_count, 0)
		row = next(row for row in plan.shares if row.share_id == f"POWER-{A}")
		self.assertEqual((row.is_calculated, row.basis_qty, row.basis_total), (1, 300, 500))
		self.assertEqual((row.quantity_basis, row.quantity, row.receiving_cost_center), ("GOOD_OUTPUT", 5000, self.data.product_line))
		# The split reaches the product cost: materials 9.4 a unit, then the three shares.
		item = next(row for row in plan.items if row.item_code == A)
		self.assertAlmostEqual(item.production_value, 47000 + 7333.33 + 4200 + 2352.94)
		self.assertEqual(sum(row.cogs for row in plan.items), 100000)

	def test_each_selling_basis(self):
		make_sample_sales(self.data)
		frappe.db.set_value("Item", A, {"weight_per_unit": 1, "weight_uom": "Kg"})
		frappe.db.set_value("Item", B, {"weight_per_unit": 500, "weight_uom": "Gram"})
		self.ensure_weight_units()
		lines = ("FREIGHT", "COMMISSION")
		plan = self.draft(totals_with(FREIGHT="Sold Quantity", COMMISSION="Net Sales Value"), shares_without(*lines))
		self.assertEqual(self.amounts(plan, "FREIGHT"), {"SALE-01": 3294.12, "SALE-02": 1411.77, "SALE-03": 1882.35, "SALE-04": 1411.76})
		# Every line nets 20 a unit, so value follows quantity: 4,000 by 70, 30, 40 and 30 thousand.
		self.assertEqual(self.amounts(plan, "COMMISSION"), {"SALE-01": 1647.06, "SALE-02": 705.88, "SALE-03": 941.18, "SALE-04": 705.88})
		row = next(row for row in plan.shares if row.share_id == "COMMISSION-SALE-02")
		self.assertEqual((row.quantity_basis, row.customer, row.sales_channel, row.item_code), ("SALES_VALUE", self.data.safa, "Local", A))
		plan.load_tables(totals_with(FREIGHT="Sold Weight", COMMISSION="Net Sales Value"), shares_without(*lines))
		# 3,500 and 1,500 kg of A; 2,000 and 1,500 units of B at half a kilo.
		self.assertEqual(self.amounts(plan, "FREIGHT"), {"SALE-01": 4148.15, "SALE-02": 1777.78, "SALE-03": 1185.18, "SALE-04": 888.89})
		self.assertEqual(plan.issues_count, 0)

	def ensure_weight_units(self):
		for unit in ("Kg", "Gram"):
			if not frappe.db.exists("UOM", unit):
				frappe.get_doc({"doctype": "UOM", "uom_name": unit}).insert(ignore_permissions=True)
		if not frappe.db.exists("UOM Conversion Factor", {"from_uom": "Kg", "to_uom": "Gram"}):
			if not frappe.db.exists("UOM Category", "Mass"):
				frappe.get_doc({"doctype": "UOM Category", "category_name": "Mass"}).insert(ignore_permissions=True)
			frappe.get_doc({"doctype": "UOM Conversion Factor", "category": "Mass", "from_uom": "Kg", "to_uom": "Gram", "value": 1000}).insert(ignore_permissions=True)

	def test_net_sales_and_quantity_are_after_returns(self):
		make_budget(self.data, items=[
			dict(sales_row_id="R-1", item_code=A, planned_qty=100, planned_rate=10, planned_return_quantity=50),
			dict(sales_row_id="R-2", item_code=B, planned_qty=150, planned_rate=10),
		])
		plan = self.draft_of_new_plan([
			dict(line_id="FREIGHT", basis="Sold Quantity"), dict(line_id="COMMISSION", basis="Net Sales Value"),
		], amount=400)
		self.assertEqual(self.amounts(plan, "FREIGHT"), {"R-1": 100, "R-2": 300})
		self.assertEqual(self.amounts(plan, "COMMISSION"), {"R-1": 100, "R-2": 300})

	def draft_of_new_plan(self, lines, amount, company=None, treatment="SELLING", items=()):
		"""A plan typed on the screen, without any file."""
		company = company or self.data.company
		plan = frappe.new_doc("Item Cost Plan")
		plan.update({"company": company, "fiscal_year": self.data.fiscal_year, "budget_month": "January"})
		for line in lines:
			plan.append("totals", {
				"line_id": line["line_id"], "account": ensure_account(company, "RB Labor"), "cost_type": line["line_id"], "treatment": treatment,
				"original_cost_center": ensure_cost_center(company, "1001", "RB Factory"), "monthly_amount": amount, "allocation_basis": line["basis"],
			})
		for item in items:
			plan.append("items", item)
		plan.insert()
		return frappe.get_doc("Item Cost Plan", plan.name)

	def test_cents_close_on_three_equal_items(self):
		items = [A, B, "RB-ITEM-C"]
		make_budget(self.data, items=[dict(item_code=code, planned_qty=10, planned_rate=30) for code in items])
		plan = self.draft_of_new_plan([dict(line_id="X", basis="Production Quantity")], 100, treatment="ELIGIBLE_CONVERSION")
		self.assertEqual(self.amounts(plan, "X"), {A: 33.34, B: 33.33, "RB-ITEM-C": 33.33})

	def test_retained_amount_is_not_split(self):
		make_sample_sales(self.data)
		totals = totals_with(POWER="Machine Hours")
		totals[2][7:11] = [7500, 500, "Idle capacity approved by finance", "Period expense"]
		plan = self.draft(totals, shares_without("POWER"), HOURS)
		self.assertEqual(self.amounts(plan, "POWER"), {A: 4200, B: 2800})
		self.assertEqual(plan.total_retained, 500)

	def test_excluded_item_takes_no_factory_share(self):
		make_sample_sales(self.data)
		plan = self.draft(totals_with(POWER="Production Quantity"), shares_without("POWER"))
		next(row for row in plan.items if row.item_code == B).exclude_from_allocation = 1
		plan.save()
		self.assertEqual(self.amounts(plan, "POWER"), {A: 7000})

	# ---- the file stays the default
	def test_file_without_the_new_columns_is_unchanged(self):
		make_sample_sales(self.data)
		plan = make_cost_plan(self.data, submit=False)
		self.assertEqual({row.allocation_basis for row in plan.totals}, {"From File"})
		self.assertFalse([row for row in plan.shares if row.is_calculated])
		before = (plan.file_hash, plan.fingerprint)
		self.assertTrue(plan.load_tables(totals_with(), SAMPLE_SHARES)["unchanged"])
		self.assertEqual((plan.file_hash, plan.fingerprint), before)

	def test_file_and_automatic_lines_together(self):
		make_sample_sales(self.data)
		totals, shares = totals_with(POWER="Machine Hours"), shares_without("POWER")
		plan = self.draft(totals, shares, HOURS)
		self.assertEqual(self.amounts(plan, "LABOR"), {A: 6600, B: 4400})
		names = {row.share_id: row.name for row in plan.shares}
		self.assertEqual(len(names), 14)
		self.assertTrue(plan.load_tables(totals, shares, HOURS)["unchanged"])
		plan = frappe.get_doc("Item Cost Plan", plan.name)
		self.assertEqual({row.share_id: row.name for row in plan.shares}, names)
		self.assertEqual([row.idx for row in plan.shares], list(range(1, 15)))

	def test_shares_for_an_automatic_line_are_refused_in_the_file(self):
		make_sample_sales(self.data)
		with self.assertRaisesRegex(frappe.ValidationError, "split by Machine Hours"):
			self.draft(totals_with(POWER="Machine Hours"), SAMPLE_SHARES, HOURS)

	def test_file_line_still_needs_its_shares(self):
		make_sample_sales(self.data)
		with self.assertRaisesRegex(frappe.ValidationError, "difference"):
			self.draft(totals_with(POWER="Machine Hours"), [], HOURS)

	def test_edited_share_is_worked_out_again_and_back_to_file_drops_it(self):
		make_sample_sales(self.data)
		plan = self.draft(totals_with(POWER="Machine Hours"), shares_without("POWER"), HOURS)
		next(row for row in plan.shares if row.share_id == f"POWER-{A}").amount = 1
		plan.save()
		self.assertEqual(self.amounts(plan, "POWER"), {A: 4200, B: 2800})
		next(row for row in plan.totals if row.line_id == "POWER").allocation_basis = "From File"
		with self.assertRaisesRegex(frappe.ValidationError, "difference"):
			plan.save()

	def test_workbook_round_trip(self):
		make_sample_sales(self.data)
		download_template()
		from openpyxl import load_workbook

		book = load_workbook(io.BytesIO(frappe.response["filecontent"]))
		self.assertEqual(book.sheetnames, ["Totals", "Shares", "Items"])
		self.assertEqual([cell.value for cell in book["Totals"][1]], totals_with()[0])
		for row in totals_with(LABOR="Labour Hours", POWER="Machine Hours", DEPRECIATION="Production Quantity", FREIGHT="Sold Quantity", COMMISSION="Net Sales Value")[1:]:
			book["Totals"].append(row)
		book["Items"].append([A, 440, 300, 6000])
		book["Items"].append([B, 220, 200, None])
		out = io.BytesIO()
		book.save(out)
		plan = make_cost_plan(self.data, submit=False)
		tables = cost_file.read_workbook(out.getvalue())
		plan.load_tables(*tables)
		items = {row.item_code: row for row in plan.items}
		self.assertEqual((items[A].production_qty, items[A].production_qty_source, items[B].production_qty), (6000, "Items sheet", 3500))
		self.assertEqual(self.amounts(plan, "DEPRECIATION"), {A: 2526.32, B: 1473.68})
		self.assertTrue(plan.load_tables(*tables)["unchanged"])
		# A later file that brings no production gives it back to the plan.
		plan.load_tables(tables[0], tables[1], HOURS)
		self.assertEqual({row.item_code: row.production_qty for row in plan.items}, {A: 5000, B: 3500})

	def test_items_sheet_problems(self):
		make_sample_sales(self.data)
		for rows, message in (
			([["NO-SUCH-ITEM", 1, 1]], "Item code not found"), ([[A, 1, 1], [A, 2, 2]], "appears twice"), ([[A, -1, 1]], "Cannot be negative"),
		):
			with self.assertRaisesRegex(frappe.ValidationError, message):
				self.draft(totals_with(), SAMPLE_SHARES, [HOURS[0], *rows])
			frappe.db.rollback()
			make_sample_sales(self.data)
		with self.assertRaisesRegex(frappe.ValidationError, "in the Shares sheet"):
			self.draft(totals_with(), SAMPLE_SHARES, [["item_code", "production_qty"], [A, 4999]])

	# ---- what stops the plan
	def assert_blocked(self, plan, line_id, *texts):
		for text in texts:
			self.assertIn(text, self.problem(plan, line_id))
		self.assertFalse(self.amounts(plan, line_id))
		with self.assertRaisesRegex(frappe.ValidationError, "exceptions"):
			self.approve(plan)

	def test_missing_hours_keep_the_draft_and_stop_approval(self):
		make_sample_sales(self.data)
		plan = self.draft(totals_with(POWER="Machine Hours"), shares_without("POWER"), [HOURS[0], [A, 0, 300]])
		self.assert_blocked(plan, "POWER", B)
		plan = frappe.get_doc("Item Cost Plan", plan.name)
		next(row for row in plan.items if row.item_code == B).machine_hours = 200
		plan.save()
		self.assertEqual((plan.issues_count, self.problem(plan, "POWER")), (0, ""))
		self.assertEqual(self.approve(plan).plan_status, "Active")

	def test_hours_without_production(self):
		make_sample_sales(self.data)
		plan = self.draft(totals_with(POWER="Machine Hours"), shares_without("POWER"), [*HOURS, ["RB-ITEM-D", 0, 10]])
		self.assert_blocked(plan, "POWER", "RB-ITEM-D", "no production")

	def test_missing_weight_and_unknown_conversion(self):
		make_sample_sales(self.data)
		self.ensure_weight_units()
		frappe.db.set_value("Item", A, {"weight_per_unit": 1, "weight_uom": "Kg"})
		frappe.db.set_value("Item", B, {"weight_per_unit": 0, "weight_uom": None})
		plan = self.draft(totals_with(FREIGHT="Sold Weight"), shares_without("FREIGHT"))
		self.assert_blocked(plan, "FREIGHT", B)
		frappe.get_doc({"doctype": "UOM", "uom_name": "RB Sack"}).insert()
		frappe.db.set_value("Item", B, {"weight_per_unit": 1, "weight_uom": "RB Sack"})
		plan = frappe.get_doc("Item Cost Plan", plan.name)
		plan.save()
		self.assert_blocked(plan, "FREIGHT", "conversion factor", "RB Sack")

	def test_different_units_are_not_added(self):
		self.ensure_weight_units()
		code = "RB-ITEM-KG"
		ensure_item(code)
		frappe.db.set_value("Item", code, "stock_uom", "Kg")
		frappe.clear_document_cache("Item", code)
		make_budget(self.data, items=[dict(item_code=item, planned_qty=10, planned_rate=30) for item in (A, code)])
		plan = self.draft_of_new_plan([dict(line_id="X", basis="Production Quantity")], 100, treatment="ELIGIBLE_CONVERSION")
		self.assert_blocked(plan, "X", "Kg", "Nos")

	def test_zero_basis(self):
		make_sample_sales(self.data)
		plan = self.draft(totals_with(POWER="Production Quantity"), shares_without("POWER"))
		for row in plan.items:
			row.exclude_from_allocation = 1
		plan.save()
		self.assert_blocked(plan, "POWER", "zero")

	def test_basis_must_suit_the_treatment(self):
		make_sample_sales(self.data)
		for bases in (dict(FREIGHT="Machine Hours"), dict(POWER="Net Sales Value"), dict(POWER="Floor Area")):
			with self.assertRaisesRegex(frappe.ValidationError, "allocation_basis"):
				self.draft(totals_with(**bases), shares_without(*bases))
			frappe.db.rollback()
			make_sample_sales(self.data)

	def test_colliding_share_id(self):
		make_sample_sales(self.data)
		shares = shares_without("POWER")
		shares[1][0] = f"POWER-{A}"
		plan = self.draft(totals_with(POWER="Machine Hours"), shares, HOURS)
		self.assert_blocked(plan, "POWER", f"POWER-{A}")

	def test_production_change_warns_about_the_hours(self):
		make_sample_sales(self.data)
		plan = self.draft(totals_with(LABOR="Labour Hours", POWER="Machine Hours", DEPRECIATION="Machine Hours"), shares_without("LABOR", "POWER", "DEPRECIATION"), HOURS)

		def warned():
			return [text for text in map(str, frappe.get_message_log()) if "hours did not" in text]

		row = next(row for row in plan.items if row.item_code == A)
		frappe.clear_messages()
		row.production_qty, row.production_qty_source = 5500, "Manual"
		plan.save()
		self.assertEqual(len(warned()), 1)
		self.assertIn(A, warned()[0])
		self.assertNotIn(B, warned()[0])
		frappe.clear_messages()
		row.update({"production_qty": 6000, "labour_hours": 480, "machine_hours": 330})
		plan.save()
		self.assertEqual(warned(), [])

	def test_sales_change_after_saving_needs_a_new_review(self):
		budgets = make_sample_sales(self.data)
		plan = self.draft(totals_with(FREIGHT="Sold Quantity", COMMISSION="Net Sales Value"), shares_without("FREIGHT", "COMMISSION"))
		make_change(budgets[0], "Remove Item", [dict(item_code=B)])
		with self.assertRaisesRegex(frappe.ValidationError, "changed since the draft was saved"):
			self.approve(plan)
		# The refused approval left the draft as it was; saving it brings the new shares.
		plan = frappe.get_doc("Item Cost Plan", plan.name)
		plan.save()
		self.assertEqual(set(self.amounts(plan, "FREIGHT")), {"SALE-01", "SALE-02", "SALE-04"})
		self.assertEqual(self.approve(plan).plan_status, "Active")

	# ---- after approval
	def test_contract_keeps_its_shape(self):
		make_sample_sales(self.data)
		lines = ("LABOR", "POWER", "DEPRECIATION", "FREIGHT", "COMMISSION")
		plan = self.approve(self.draft(totals_with(
			LABOR="Labour Hours", POWER="Machine Hours", DEPRECIATION="Production Quantity", FREIGHT="Sold Quantity", COMMISSION="Net Sales Value",
		), shares_without(*lines), HOURS))
		result = read_approved_plan(self.data.company, "2027-01-01", "2027-01-31")
		self.assertEqual((result["status"], [issue for issue in result["issues"] if issue["severity"] == "ERROR"]), ("COMPLETE", []))
		self.assertEqual({tuple(row) for row in result["rows"]}, {ROW_FIELDS})
		factory = [row for row in result["rows"] if row["event"] == "CONVERSION_SHARE"]
		selling = [row for row in result["rows"] if row["event"] == "SELLING_SHARE"]
		self.assertEqual((len(factory), {row["reason"] for row in factory}, {row["layer"] for row in factory}), (6, {"GOOD_OUTPUT"}, {"DRIVER"}))
		self.assertEqual({(row["item_code"], row["qty"]) for row in factory}, {(A, 5000), (B, 3500)})
		self.assertEqual((len(selling), {row["reason"] for row in selling}), (8, {"DIRECT_SALE", "SALES_VALUE"}))
		self.assertEqual(round(sum(row["signed_base_amount"] for row in selling), 2), -12000)
		self.assertEqual(plan.total_cogs, 100000)

	def test_revision_carries_the_basis_and_hours(self):
		make_sample_sales(self.data)
		plan = self.approve(self.draft(totals_with(POWER="Machine Hours"), shares_without("POWER"), HOURS))
		revision = frappe.get_doc("Item Cost Plan", create_revision(plan.name, "New tariff"))
		self.assertEqual(revision.fingerprint, plan.fingerprint)
		next(row for row in revision.items if row.item_code == B).machine_hours = 300
		revision.save()
		self.assertEqual(self.amounts(revision, "POWER"), {A: 3500, B: 3500})
		self.assertEqual(self.amounts(frappe.get_doc("Item Cost Plan", plan.name), "POWER"), {A: 4200, B: 2800})

	def test_two_companies_split_the_same_expense_differently(self):
		make_sample_sales(self.data)
		first = self.draft(totals_with(POWER="Machine Hours"), shares_without("POWER"), HOURS)
		other = self.data.company_b
		make_budget(self.data, company=other, customer_category=self.data.category_b,
			items=[dict(item_code=code, planned_qty=qty, planned_rate=30) for code, qty in ((A, 100), (B, 300))])
		center = ensure_cost_center(other, "7201", "RB Line B")
		item = frappe.get_doc("Item", A)
		item.append("item_defaults", item_default(other, selling_cost_center=center))
		item.save()
		second = self.draft_of_new_plan([dict(line_id="POWER", basis="Production Quantity")], 1000, company=other, treatment="ELIGIBLE_CONVERSION")
		self.assertEqual(self.amounts(second, "POWER"), {A: 250, B: 750})
		self.assertEqual({row.item_code: row.receiving_cost_center for row in second.shares}, {A: center, B: None})
		first.save()
		self.assertEqual(self.amounts(first, "POWER"), {A: 4200, B: 2800})
