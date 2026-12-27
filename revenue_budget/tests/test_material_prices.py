import frappe
from frappe.tests.utils import FrappeTestCase

from revenue_budget.material_prices import price_list_rates
from revenue_budget.tests.utils import ensure_item, ensure_price_list, set_price, setup_master_data

LIST = "RB Budget Materials"


class TestMaterialPrices(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.data = setup_master_data()
		for code in ("RB-MAT-X", "RB-MAT-Y"):
			ensure_item(code)
		ensure_price_list(LIST)
		frappe.db.commit()  # nosemgrep: shared master data

	def tearDown(self):
		frappe.db.rollback()

	def rates(self, on_date="2027-01-01", price_list=LIST):
		return price_list_rates(price_list, ["RB-MAT-X", "RB-MAT-Y"], on_date, "EGP")

	def test_price_in_force_on_the_date_and_gaps_are_left_out(self):
		set_price(LIST, "RB-MAT-X", 5)
		set_price(LIST, "RB-MAT-X", 6, valid_from="2027-03-01")
		set_price(LIST, "RB-MAT-X", 4, valid_from="2026-01-01", valid_upto="2026-12-31")
		self.assertEqual(self.rates(), {"RB-MAT-X": 5})
		self.assertEqual(self.rates("2027-03-15"), {"RB-MAT-X": 6})
		self.assertEqual(self.rates("2026-06-01"), {"RB-MAT-X": 4})

	def test_price_in_another_uom_is_brought_to_the_stock_unit(self):
		if not frappe.db.exists("UOM", "RB Carton"):
			frappe.get_doc({"doctype": "UOM", "uom_name": "RB Carton"}).insert(ignore_permissions=True)
		item = frappe.get_doc("Item", "RB-MAT-Y")
		item.append("uoms", {"uom": "RB Carton", "conversion_factor": 12})
		item.save(ignore_permissions=True)
		set_price(LIST, "RB-MAT-Y", 18, uom="RB Carton")
		self.assertEqual(self.rates(), {"RB-MAT-Y": 1.5})
		# A price already in the stock unit wins over one that needs converting.
		set_price(LIST, "RB-MAT-Y", 2)
		self.assertEqual(self.rates(), {"RB-MAT-Y": 2})

	def test_foreign_price_list_needs_a_buying_exchange_rate(self):
		ensure_price_list("RB Budget Materials USD", currency="USD")
		set_price("RB Budget Materials USD", "RB-MAT-X", 0.1)
		frappe.db.delete("Currency Exchange", {"from_currency": "USD", "to_currency": "EGP"})
		with self.assertRaisesRegex(frappe.ValidationError, "exchange rate from USD to EGP"):
			self.rates(price_list="RB Budget Materials USD")
		frappe.get_doc({
			"doctype": "Currency Exchange", "from_currency": "USD", "to_currency": "EGP", "exchange_rate": 50,
			"date": "2026-12-01", "for_buying": 1, "for_selling": 0,
		}).insert(ignore_permissions=True)
		self.assertEqual(self.rates(price_list="RB Budget Materials USD"), {"RB-MAT-X": 5})

	def test_selling_or_disabled_list_is_refused(self):
		ensure_price_list("RB Selling Only", buying=0)
		with self.assertRaisesRegex(frappe.ValidationError, "not an enabled buying price list"):
			self.rates(price_list="RB Selling Only")
