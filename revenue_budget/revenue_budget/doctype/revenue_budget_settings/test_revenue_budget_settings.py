import frappe
from frappe.tests.utils import FrappeTestCase

from revenue_budget.budget_utils import company_settings
from revenue_budget.revenue_budget.doctype.item_cost_plan.item_cost_plan import material_groups
from revenue_budget.tests.utils import ensure_price_list, setup_master_data


class TestRevenueBudgetSettings(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.data = setup_master_data()

	def setUp(self):
		for name in ("RB General List", "RB List B"):
			ensure_price_list(name)
		self.root = frappe.db.get_value("Item Group", {"parent_item_group": ["in", ["", None]]}, "name")
		self.group("RB Materials", self.root, is_group=1)
		self.group("RB Wrapping", "RB Materials")

	def tearDown(self):
		frappe.db.rollback()
		frappe.clear_document_cache("Revenue Budget Settings", "Revenue Budget Settings")

	def group(self, name, parent, is_group=0):
		frappe.get_doc(
			{"doctype": "Item Group", "item_group_name": name, "parent_item_group": parent, "is_group": is_group}
		).insert(ignore_permissions=True)

	def save(self, rows, **defaults):
		settings = frappe.get_doc("Revenue Budget Settings")
		settings.update({"material_price_list": None, "raw_material_item_group": None, "packing_item_group": None, **defaults})
		settings.set("companies", rows)
		settings.save()

	def test_empty_cell_or_missing_row_uses_the_default(self):
		self.save(
			[{"company": self.data.company_b, "material_price_list": "RB List B"}],
			material_price_list="RB General List", packing_item_group="RB Wrapping",
		)
		own = company_settings(self.data.company_b)
		self.assertEqual((own.material_price_list, own.packing_item_group), ("RB List B", "RB Wrapping"))
		self.assertEqual(company_settings(self.data.company).material_price_list, "RB General List")

	def test_no_default_means_no_price_list_for_other_companies(self):
		self.save([{"company": self.data.company_b, "material_price_list": "RB List B"}])
		self.assertIsNone(company_settings(self.data.company).material_price_list or None)

	def test_inner_group_wins_when_one_is_inside_the_other(self):
		self.save([
			{"company": self.data.company, "raw_material_item_group": "RB Materials", "packing_item_group": "RB Wrapping"},
			{"company": self.data.company_b, "raw_material_item_group": "RB Wrapping", "packing_item_group": "RB Materials"},
		])
		self.assertEqual(material_groups(self.data.company)[1], {"RB Wrapping"})
		self.assertEqual(material_groups(self.data.company_b)[1], {"RB Materials"})

	def test_wrong_rows_are_refused(self):
		ensure_price_list("RB Selling Only", buying=0)
		company = self.data.company
		for rows, message in (
			([{"company": company}, {"company": company}], "already in the table"),
			([{"company": company, "material_price_list": "RB Selling Only"}], "not an enabled buying price list"),
			([{"company": company, "raw_material_item_group": "RB Wrapping", "packing_item_group": "RB Wrapping"}], "must be different"),
		):
			with self.assertRaisesRegex(frappe.ValidationError, message):
				self.save(rows)
