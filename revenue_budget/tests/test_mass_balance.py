from decimal import Decimal
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import frappe

from revenue_budget import mass_balance as mass


def material(qty, unit="Kg"):
	return frappe._dict(stock_qty=qty, stock_uom=unit)


class TestMassBalance(TestCase):
	def setUp(self):
		self.bom = SimpleNamespace(
			name="Recipe", company="A", docstatus=0, quantity=170, uom="Kg",
			items=[material(180)], scrap_items=[material(7500, "Gram"), material(1.5)]
		)
		self.bom.get = lambda k: getattr(self.bom, k, None)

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

	def test_warn_draft_block_submit_and_legacy_plan_only_when_enabled(self):
		with (
			patch("revenue_budget.budget_utils.company_settings") as settings,
			patch.object(frappe, "get_precision", return_value=5),
		):
			settings.return_value = frappe._dict(require_bom_mass_balance=1)
			with patch.object(frappe, "msgprint") as warn:
				mass.validate(self.bom)
				warn.assert_called_once()
			self.bom.docstatus = 1
			with self.assertRaises(frappe.ValidationError):
				mass.validate(self.bom)
			plan = SimpleNamespace(company="A", items=[frappe._dict(bom=self.bom.name)])
			with patch.object(frappe, "get_doc", return_value=self.bom), self.assertRaises(frappe.ValidationError):
				mass.check_cost_plan(plan)
			settings.return_value.require_bom_mass_balance = 0
			mass.validate(self.bom)
			mass.check_cost_plan(plan)
