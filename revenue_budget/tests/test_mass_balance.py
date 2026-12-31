from decimal import Decimal
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import frappe

from revenue_budget import budget_utils
from revenue_budget import mass_balance as mass


def material(stock_qty, unit="Kg", **more):
	return frappe._dict(stock_qty=stock_qty, stock_uom=unit, **more)


def conversion(source, target, value):
	return frappe._dict(from_uom=source, to_uom=target, value=value)


class TestMassBalance(TestCase):
	def setUp(self):
		self.bom = SimpleNamespace(
			name="Recipe", company="A", docstatus=0, quantity=170, uom="Kg",
			items=[material(180)], scrap_items=[material(7500, "Gram"), material(1.5)]
		)
		self.bom.get = lambda k: getattr(self.bom, k, None)
		self.plan = SimpleNamespace(company="A", items=[frappe._dict(bom=self.bom.name)])
		self.company = frappe._dict(company="A", require_bom_mass_balance=mass.BLOCK)
		self.settings = frappe._dict(
			companies=[self.company], material_price_list="Default", require_bom_mass_balance=mass.BLOCK
		)
		self.mock(budget_utils, "get_settings", self.settings)
		self.mock(frappe, "get_precision", 5)
		# frappe.throw itself uses msgprint. Spy on it without suppressing validation errors.
		messages = patch.object(frappe, "msgprint", wraps=frappe.msgprint)
		self.addCleanup(messages.stop)
		self.warn = messages.start()
		self.recipe = self.mock(frappe, "get_doc", self.bom)
		self.conversions = self.mock(frappe, "get_all", [])

	def mock(self, obj, name, value):
		patcher = patch.object(obj, name, return_value=value)
		self.addCleanup(patcher.stop)
		return patcher.start()

	def test_units_and_process_loss_are_not_counted_twice(self):
		self.assertEqual(mass.gap_kg(self.bom, 5), Decimal("1"))
		self.bom.quantity = 171
		self.bom.process_loss_qty = 1
		self.assertEqual(mass.gap_kg(self.bom, 5), 0)
		self.bom.quantity = 172
		self.assertEqual(mass.gap_kg(self.bom, 5), -1)

	def test_mixed_units_and_rounding(self):
		self.bom.items = [material(179.000001)]
		self.assertEqual(mass.gap_kg(self.bom, 5), 0)
		self.bom.items.append(material(50, "Each"))
		self.assertIsNone(mass.gap_kg(self.bom, 5))
		self.bom.uom = "Each"
		self.assertIsNone(mass.gap_kg(self.bom, 5))

	def test_off_and_absent_company_do_not_read_recipes_or_factors(self):
		self.company.require_bom_mass_balance = "Off"
		for company in ("A", "No row"):
			self.bom.company = self.plan.company = company
			for status in (0, 1):
				self.bom.docstatus = status
				mass.validate(self.bom)
			mass.check_cost_plan(self.plan)
		self.conversions.assert_not_called()
		self.recipe.assert_not_called()
		self.warn.assert_not_called()

	def test_company_isolation_and_checkbox_compatibility(self):
		self.settings.companies.append(frappe._dict(company="B", require_bom_mass_balance="Warn Only"))
		self.assertEqual(mass.company_mode("A"), "Block Submission")
		self.assertEqual(mass.company_mode("B"), "Warn Only")
		self.assertEqual(mass.company_mode("C"), "Off")
		self.assertEqual(budget_utils.company_settings("B").material_price_list, "Default")
		for old in [1, "1", True]:
			self.company.require_bom_mass_balance = old
			self.assertEqual(mass.company_mode("A"), "Block Submission")
		for old in [0, "0", False, None, ""]:
			self.company.require_bom_mass_balance = old
			self.assertEqual(mass.company_mode("A"), "Off")

	def test_warn_only_allows_draft_and_both_submissions(self):
		self.company.require_bom_mass_balance = "Warn Only"
		mass.validate(self.bom)
		self.bom.docstatus = 1
		mass.validate(self.bom)
		mass.check_cost_plan(self.plan)
		self.assertEqual(self.warn.call_count, 3)
		for call in self.warn.call_args_list:
			self.assertIn(self.bom.name, call.args[0])
			self.assertIn("1.00000", call.args[0])

	def test_block_mode_warns_on_draft_and_blocks_both_submissions(self):
		mass.validate(self.bom)
		self.warn.assert_called_once()
		self.bom.docstatus = 1
		with self.assertRaises(frappe.ValidationError):
			mass.validate(self.bom)
		with self.assertRaises(frappe.ValidationError):
			mass.check_cost_plan(self.plan)

	def test_balanced_boms_are_silent_in_both_active_modes(self):
		self.bom.quantity = 171
		self.bom.docstatus = 1
		for mode in (mass.WARN, mass.BLOCK):
			self.company.require_bom_mass_balance = mode
			mass.validate(self.bom)
			mass.check_cost_plan(self.plan)
		self.warn.assert_not_called()

	def test_plan_checks_unique_names_and_reports_all_gaps_together(self):
		self.company.require_bom_mass_balance = mass.WARN
		self.plan.items += [frappe._dict(bom="Recipe"), frappe._dict(bom="Second"), frappe._dict()]
		second = SimpleNamespace(**vars(self.bom))
		second.name = "Second"
		self.recipe.side_effect = [self.bom, second]
		mass.check_cost_plan(self.plan)
		self.assertEqual(self.recipe.call_count, 2)
		self.conversions.assert_called_once()
		self.warn.assert_called_once()
		self.assertEqual(self.warn.call_args.args[0].count("Recipe"), 1)
		self.assertIn("Second", self.warn.call_args.args[0])

	def test_no_partial_total_for_unrelated_units_or_missing_weights(self):
		self.bom.docstatus = 1
		for target, component, scrap in (
			("Kg", "Each", "Kg"), ("Kg", "Litre", "Kg"), ("Box", "Kg", "Kg"),
			("Kg", "Kg", "Piece"), ("Kg", "", "Kg"),
		):
			self.bom.uom = target
			self.bom.items = [material(180), material(3, component)]
			self.bom.scrap_items = [material(9, scrap)]
			mass.validate(self.bom)
			mass.check_cost_plan(self.plan)
		self.bom.items = [material(10, "Hour", is_stock_item=0)]
		mass.validate(self.bom)
		self.warn.assert_not_called()

	def test_site_mass_units_and_already_converted_stock_quantity(self):
		self.conversions.return_value = [
			conversion("Kg", "Microgram", 1000000000), conversion("Weight Unit", "Kg", "0.5"),
		]
		self.bom.items = [
			material(356, "Weight Unit", qty=2, uom="Bag", conversion_factor=178),
			material(1000000000, "Microgram"),
			material(1, "Hour", is_stock_item=0),
		]
		self.bom.docstatus = 1
		mass.validate(self.bom)
		self.warn.assert_not_called()
		self.conversions.assert_called_once_with(
			"UOM Conversion Factor", filters={"category": "Mass"}, fields=["from_uom", "to_uom", "value"]
		)
		self.bom.quantity = 169
		with self.assertRaises(frappe.ValidationError):
			mass.validate(self.bom)

	def test_ambiguous_and_invalid_rates_cannot_trigger_a_false_block(self):
		self.bom.docstatus = 1
		self.bom.items = [material(180, "Weight Unit")]
		for rates in (
			[conversion("Kg", "Weight Unit", 0)],
			[conversion("Weight Unit", "Kg", -1)],
			[conversion("Kg", "Weight Unit", 3), conversion("Weight Unit", "Kg", 2)],
		):
			self.conversions.return_value = rates
			mass.validate(self.bom)
		self.warn.assert_not_called()
