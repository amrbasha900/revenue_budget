"""The BOM ticked for plan cost, on real BOMs: the cost plan's materials and the reports must agree."""

from unittest.mock import patch

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields
from frappe.tests.utils import FrappeTestCase

from revenue_budget import plan_bom
from revenue_budget.plan_bom import PLAN_COST_FIELD, PlanBOMs
from revenue_budget.revenue_budget.report.revenue_budget_material_requirements.requirements import compile_recipes
from revenue_budget.revenue_budget.report.revenue_budget_material_requirements.sources import load_bom_data
from revenue_budget.tests.utils import COMPANY_A, COMPANY_B, ensure_item, make_bom, setup_master_data

BOX, BAG, HERB, PAPER = "RB-PB-BOX", "RB-PB-BAG", "RB-PB-HERB", "RB-PB-PAPER"


class TestPlanBOM(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		setup_master_data()
		for code in (BOX, BAG, HERB, PAPER):
			ensure_item(code)
		if not frappe.get_meta("BOM").has_field(PLAN_COST_FIELD):
			create_custom_fields(
				{"BOM": [{"fieldname": PLAN_COST_FIELD, "label": "Plan Cost BOM", "fieldtype": "Check", "insert_after": "is_default"}]}
			)
			cls.addClassCleanup(cls.drop_field)
		frappe.db.commit()  # nosemgrep: test master data must survive the per-test rollback

	@staticmethod
	def drop_field():
		frappe.delete_doc("Custom Field", f"BOM-{PLAN_COST_FIELD}", force=True)
		frappe.db.commit()  # nosemgrep: the other test modules run on a site without the field
		frappe.clear_cache(doctype="BOM")

	def setUp(self):
		frappe.set_user("Administrator")
		self.lists = 0

	def tearDown(self):
		frappe.db.rollback()

	def bom(self, item_code, materials, tick=False, company=COMPANY_A, **more):
		"""Each new BOM takes the default from the one before it, as in ERPNext."""
		self.lists += 1
		name = make_bom(item_code, materials, company=company, price_list=f"RB PB Prices {self.lists}", **more).name
		if tick:
			frappe.db.set_value("BOM", name, PLAN_COST_FIELD, 1)
		return name

	def check(self, bom, qty, amount, company=COMPANY_A, item=BOX):
		"""The plan and the reports use the same BOM, quantities and saved cost for one unit."""
		found = PlanBOMs(company).materials(item)
		self.assertEqual(found.bom, bom)
		total = {}
		for row in found.rows:
			total[row.item_code] = total.get(row.item_code, 0) + row.stock_qty / found.quantity
		self.assertEqual(total, qty)
		self.assertAlmostEqual(sum(row.amount for row in found.rows) / found.quantity, amount)
		items, roots, boms = load_bom_data(company, {item})
		self.assertEqual(roots, {item: bom})
		recipes, _unpriced = compile_recipes(boms, items, None, None, {}, False, True)
		self.assertAlmostEqual(recipes[bom].unit_cost, amount)
		return boms

	def test_ticked_bom_wins_over_the_default(self):
		ticked = self.bom(BOX, [(HERB, 2, 5)], tick=True)
		default = self.bom(BOX, [(HERB, 3, 5)])
		self.assertEqual(frappe.db.get_value("BOM", {"item": BOX, "is_default": 1, "is_active": 1}), default)
		self.check(ticked, {HERB: 2}, 10)

	def test_default_is_used_when_no_active_bom_is_ticked(self):
		old = self.bom(BOX, [(HERB, 2, 5)], tick=True)
		default = self.bom(BOX, [(HERB, 3, 5)])
		frappe.db.set_value("BOM", old, "is_active", 0)
		self.check(default, {HERB: 3}, 15)

	def test_site_without_the_field_uses_the_default(self):
		self.bom(BOX, [(HERB, 2, 5)], tick=True)
		default = self.bom(BOX, [(HERB, 3, 5)])
		sources = "revenue_budget.revenue_budget.report.revenue_budget_material_requirements.sources"
		with patch.object(plan_bom, "has_plan_cost_field", return_value=False), patch(f"{sources}.has_plan_cost_field", return_value=False):
			self.check(default, {HERB: 3}, 15)

	def test_ticked_component_bom_replaces_the_linked_one(self):
		linked = self.bom(BAG, [(HERB, 20, 1)], quantity=10)
		box = self.bom(BOX, [(BAG, 4, 2), (PAPER, 1, 3)])
		self.assertEqual(frappe.db.get_value("BOM Item", {"parent": box, "item_code": BAG}, "bom_no"), linked)
		self.check(box, {HERB: 8, PAPER: 1}, 11)
		ticked = self.bom(BAG, [(HERB, 30, 1), (PAPER, 10, 1)], quantity=10, tick=True)
		boms = self.check(box, {HERB: 12, PAPER: 5}, 19)
		self.assertEqual(set(boms), {box, ticked})

	def test_unticked_newer_component_bom_keeps_the_linked_one(self):
		linked = self.bom(BAG, [(HERB, 2, 1)])
		box = self.bom(BOX, [(BAG, 4, 2)])
		self.bom(BAG, [(HERB, 5, 1)])
		self.assertEqual(set(self.check(box, {HERB: 8}, 8)), {box, linked})

	def test_do_not_explode_keeps_the_component_as_a_material(self):
		self.bom(BAG, [(HERB, 2, 1)], tick=True)
		box = self.bom(BOX, [(BAG, 4, 2)])
		frappe.db.set_value("BOM Item", {"parent": box}, {"do_not_explode": 1, "bom_no": None, "base_amount": 8})
		frappe.db.set_value("BOM Explosion Item", {"parent": box}, {"item_code": BAG, "stock_qty": 4, "amount": 8})
		self.check(box, {BAG: 4}, 8)

	def test_ticked_component_bom_made_from_its_own_product(self):
		"""Repacking: the ticked BOM of the bag is made from the box, so the bag stays a material."""
		self.bom(BAG, [(HERB, 2, 1)])
		box = self.bom(BOX, [(BAG, 4, 2)])
		repack = self.bom(BAG, [(HERB, 1, 1)], tick=True)
		# ERPNext refuses this loop at entry when it sees it, so it is written directly.
		frappe.db.set_value("BOM Item", {"parent": repack}, {"item_code": BOX, "bom_no": box})
		boms = self.check(box, {BAG: 4}, frappe.db.get_value("BOM Item", {"parent": box}, "base_amount"))
		self.assertTrue(boms[box]["components"][0]["loop"])

	def test_each_company_uses_its_own_ticked_bom(self):
		first = self.bom(BOX, [(HERB, 2, 5)], tick=True)
		second = self.bom(BOX, [(HERB, 4, 5)], tick=True, company=COMPANY_B)
		self.bom(BOX, [(HERB, 9, 5)])
		self.check(first, {HERB: 2}, 10)
		self.check(second, {HERB: 4}, 20, company=COMPANY_B)

	def test_several_ticked_boms_use_the_default_then_the_newest_and_warn(self):
		older = self.bom(BOX, [(HERB, 2, 5)], tick=True)
		newer = self.bom(BOX, [(HERB, 3, 5)], tick=True)
		self.bom(BOX, [(HERB, 9, 5)])
		frappe.db.set_value("BOM", older, "creation", "2020-01-01")
		frappe.clear_messages()
		self.check(newer, {HERB: 3}, 15)
		self.assertIn(newer, str(frappe.get_message_log()))
		frappe.db.set_value("BOM", older, "is_default", 1)
		self.check(older, {HERB: 2}, 10)
