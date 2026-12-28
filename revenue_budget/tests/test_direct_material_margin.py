"""Direct Material Margin on real budgets, BOMs and prices of a test site."""

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt

from revenue_budget.revenue_budget.report.direct_material_margin import direct_material_margin as report
from revenue_budget.revenue_budget.report.direct_material_margin import sales
from revenue_budget.tests.utils import (
	ensure_item,
	ensure_price_list,
	ensure_user,
	make_budget,
	set_price,
	setup_master_data,
)
from revenue_budget.tests.utils import (
	make_bom as make_priced_bom,
)

PRICES = "RB Margin Prices"
ANISE, MINT, PLAIN = "RB-DMM-ANISE", "RB-DMM-MINT", "RB-DMM-PLAIN"
FILTER_BAG = "RB-DMM-BAG"
# Stock UOM is Nos, so quantities are whole: herb in grams, paper and string per filter, one carton per box.
RATES = {"RB-DMM-HERB": 0.15, "RB-DMM-PAPER": 0.05, "RB-DMM-STRING": 0.025, "RB-DMM-CARTON": 1.2, "RB-DMM-WRAP": 0.2}


def make_bom(item_code, materials, **more):
	"""Each BOM is costed from a list of its own: ERPNext refuses a second price of a shared material."""
	return make_priced_bom(item_code, materials, price_list=f"{item_code} BOM Prices", **more)


class TestDirectMaterialMargin(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.data = setup_master_data()
		for code in (ANISE, MINT, PLAIN, FILTER_BAG, *RATES, "RB-DMM-NOPRICE"):
			ensure_item(code)
		ensure_price_list(PRICES)
		frappe.db.commit()  # nosemgrep: test master data must survive the per-test rollback

	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.set_single_value("Revenue Budget Settings", "material_price_list", PRICES)
		for code, rate in RATES.items():
			set_price(PRICES, code, rate)
		# 10 bags take 15 g of herb; a box of anise takes 12 bags.
		make_bom(FILTER_BAG, [("RB-DMM-HERB", 15, 9), ("RB-DMM-PAPER", 10, 9), ("RB-DMM-STRING", 10, 9)], quantity=10)
		make_bom(ANISE, [(FILTER_BAG, 12, 9), ("RB-DMM-CARTON", 1, 9), ("RB-DMM-WRAP", 1, 9)])
		self.contents = {ANISE: (12.0, "Filter"), MINT: (25.0, "Filter"), PLAIN: (0.5, "Kg")}
		self.patch_contents()

	def patch_contents(self):
		original = report.item_contents
		report.item_contents = lambda codes: {code: self.contents[code] for code in codes if code in self.contents}
		self.addCleanup(setattr, report, "item_contents", original)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def anise(self, customer=None, month="January", agreement_discount=540, **line):
		values = dict(item_code=ANISE, planned_qty=1000, planned_rate=20, planned_discount_percentage=10, planned_return_quantity=20)
		budget = make_budget(self.data, customer=customer, month=month, items=[{**values, **line}])
		# Stored on the line the way the annual agreement of a customer stores its discount.
		row = budget.items[0]
		final = flt(row.planned_net_revenue) - flt(row.planned_return_amount) - agreement_discount
		row.db_set(dict(commercial_discount_amount=agreement_discount, planned_final_net_revenue=final, planned_final_net_revenue_base=final))
		return budget

	def run_report(self, **filters):
		base = {"company": self.data.company, "fiscal_year": self.data.fiscal_year}
		columns, rows, message, *rest = report.execute({**base, **filters})
		return frappe._dict(columns=[column["fieldname"] for column in columns], rows=rows, message=message,
							chart=rest[0] if rest else None, cards=rest[1] if rest else None)

	def assertFigures(self, row, **expected):
		for key, value in expected.items():
			self.assertAlmostEqual(row[key], value, places=4, msg=key)

	def test_agreed_example_after_discounts_and_returns(self):
		self.anise()
		result = self.run_report(monthly=["Direct Material Cost"])
		item, total = result.rows
		self.assertFigures(item, qty=980, content_per_unit=12, content=11760, gross_sales=20000, deductions=2900, sales=17100, cost=4900,
						   margin=12200, margin_percent=100 * 12200 / 17100, unit_cost=5, sales_per_content=17100 / 11760,
						   cost_per_content=4900 / 11760, margin_per_content=12200 / 11760, cost_1=4900, cost_2=0)
		self.assertEqual((item["content_unit"], item["row_type"], total["row_type"]), ("Filter", "item", "total"))
		self.assertFigures(total, sales=17100, cost=4900, margin=12200)
		self.assertNotIn("uncosted_sales", result.columns)

	def test_each_sales_basis_costs_the_units_it_sells(self):
		self.anise()
		self.assertFigures(self.run_report(sales_basis="After Line Discount").rows[0], qty=1000, sales=18000, cost=5000, margin=13000)
		before = self.run_report(sales_basis="Before Discounts")
		self.assertFigures(before.rows[0], qty=1000, sales=20000, cost=5000, margin=15000)
		self.assertNotIn("deductions", before.columns)

	def test_before_discounts_cost_equals_material_requirements(self):
		from revenue_budget.revenue_budget.report.revenue_budget_material_requirements import (
			revenue_budget_material_requirements as requirements,
		)

		self.anise()
		self.anise(customer=self.data.safa, month="March", planned_qty=300)
		filters = {"company": self.data.company, "fiscal_year": self.data.fiscal_year, "rate_source": "Price List", "view": "Finished Item"}
		_columns, rows, _message = requirements.execute(filters)
		self.assertAlmostEqual(rows[0]["total_value"], self.run_report(sales_basis="Before Discounts").rows[0]["cost"], places=4)

	def test_prices_come_from_the_list_of_the_selected_company(self):
		ensure_price_list("RB Margin Prices Own")
		for code, rate in RATES.items():
			set_price("RB Margin Prices Own", code, rate * 2)
		settings = frappe.get_doc("Revenue Budget Settings")
		settings.set("companies", [{"company": self.data.company, "material_price_list": "RB Margin Prices Own"}])
		settings.save()
		self.anise()
		self.assertFigures(self.run_report().rows[0], cost=9800, margin=7300)

	def test_bom_tree_opens_every_level_and_adds_up(self):
		self.anise()
		rows = self.run_report(show_bom=1, monthly=["Quantity", "Direct Material Cost"]).rows
		tree = [(row["indent"], row["label"], round(row["cost"], 4)) for row in rows]
		self.assertEqual(tree, [
			(0, ANISE, 4900), (1, FILTER_BAG, 3528), (2, "RB-DMM-HERB", 2646), (2, "RB-DMM-PAPER", 588),
			(2, "RB-DMM-STRING", 294), (1, "RB-DMM-CARTON", 1176), (1, "RB-DMM-WRAP", 196), (0, "Total", 4900),
		])
		herb = rows[2]
		self.assertFigures(herb, qty_per_unit=18, qty=17640, qty_1=17640, cost_1=2646, unit_cost=2.7, cost_share=54, cost_percent=100 * 2646 / 17100)
		self.assertNotIn("margin", herb)

	def test_customers_differ_by_price_not_by_material_cost(self):
		self.anise()
		self.anise(customer=self.data.safa, planned_rate=10, agreement_discount=0)
		result = self.run_report(view="Item > Customer")
		item, nile, safa, _total = result.rows
		self.assertEqual((nile["label"], safa["label"]), (self.data.nile, self.data.safa))
		self.assertFigures(safa, sales=8820, cost=4900, margin=3920, unit_cost=5)
		self.assertFigures(item, sales=25920, cost=9800, margin=16120)
		self.assertEqual([row["parent_id"] for row in result.rows], [None, item["row_id"], item["row_id"], None])
		by_customer = self.run_report(view="Customer > Item", show_bom=1).rows
		self.assertEqual([row["label"] for row in by_customer[:3]], [self.data.nile, ANISE, FILTER_BAG])

	def test_item_without_a_known_cost_never_shows_a_margin(self):
		make_bom(MINT, [("RB-DMM-CARTON", 1, 9), ("RB-DMM-NOPRICE", 1, 9)])
		self.anise()
		make_budget(self.data, customer=self.data.safa, items=[
			dict(item_code=MINT, planned_qty=10, planned_rate=100), dict(item_code=PLAIN, planned_qty=10, planned_rate=50)])
		result = self.run_report(sort_by="Product Margin %", monthly=["Direct Material Cost"])
		anise, *others, total = result.rows
		self.assertEqual(anise["label"], ANISE)
		for row in others:
			self.assertEqual((row["cost"], row["margin"], row["margin_percent"], row["cost_1"]), (None, None, None, None))
		# Their 1,500 of sales is in the sales total, and outside the margin and its percentage.
		self.assertFigures(total, sales=18600, uncosted_sales=1500, margin=12200, margin_percent=100 * 12200 / 17100)
		self.assertIsNone(total["content"])
		self.assertIn("uncosted_sales", result.columns)
		self.assertIn("RB-DMM-NOPRICE", result.message)
		self.assertIn(PLAIN, result.message)
		contents = {card["label"]: card["value"] for card in result.cards if card["label"].startswith("Total Content")}
		self.assertEqual(contents, {"Total Content: Filter": 11760 + 250, "Total Content: Kg": 5})

	def test_content_of_one_unit_is_blank_where_the_items_differ(self):
		self.anise()
		make_budget(self.data, items=[dict(item_code=MINT, planned_qty=10, planned_rate=100)], month="February")
		*items, total = self.run_report().rows
		self.assertEqual({row["label"]: (row["content_per_unit"], row["content"]) for row in items}, {ANISE: (12, 11760), MINT: (25, 250)})
		self.assertEqual((total["content_per_unit"], total["content"]), (None, 12010))
		customer = self.run_report(view="Customer", finished_item=[MINT]).rows[0]
		self.assertEqual((customer["content_per_unit"], customer["content"]), (25, 250))

	def test_filters(self):
		make_bom(MINT, [("RB-DMM-CARTON", 1, 9)])
		self.anise()
		self.anise(month="March")
		make_budget(self.data, customer=self.data.safa, is_export=1, items=[dict(item_code=MINT, planned_qty=10, planned_rate=100)])

		def labels(**filters):
			return [row["label"] for row in self.run_report(**filters).rows if row["row_type"] == "item"]

		self.assertEqual(labels(), [ANISE, MINT])
		self.assertEqual(labels(channel="Export"), [MINT])
		self.assertEqual(labels(channel="Local"), [ANISE])
		self.assertEqual(labels(customer=[self.data.safa]), [MINT])
		self.assertEqual(labels(customer=[self.data.safa, self.data.nile]), [ANISE, MINT])
		self.assertEqual(labels(finished_item=[MINT]), [MINT])
		self.assertEqual(labels(raw_material=["RB-DMM-HERB"]), [ANISE])
		self.assertEqual(labels(raw_material=["RB-DMM-CARTON"]), [ANISE, MINT])
		self.assertEqual(labels(sort_by="Name"), [ANISE, MINT])
		march = self.run_report(from_month="February", to_month="April", finished_item=[ANISE], monthly=["Sales"])
		self.assertFigures(march.rows[0], qty=980, sales_3=17100)
		self.assertIn("sales_2", march.columns)
		self.assertNotIn("sales_1", march.columns)
		for bad in ({"view": "x"}, {"from_month": "Smarch"}, {"customer": {"a": 1}}, {"monthly": ["x"]},
					{"from_month": "April", "to_month": "January"}):
			with self.assertRaises(frappe.ValidationError):
				self.run_report(**bad)

	def test_rankings_match_the_table(self):
		make_bom(MINT, [("RB-DMM-CARTON", 5, 9)])
		self.anise()
		make_budget(self.data, customer=self.data.safa, items=[
			dict(item_code=MINT, planned_qty=10, planned_rate=5), dict(item_code=PLAIN, planned_qty=10, planned_rate=50)])
		cards = report.get_rankings({"company": self.data.company, "fiscal_year": self.data.fiscal_year})
		self.assertEqual([row["code"] for row in cards["top_margin"]], [ANISE, MINT])
		self.assertEqual([(row["code"], row["margin"]) for row in cards["losses"]], [(MINT, -10)])
		self.assertEqual(cards["low_percent"][0]["code"], MINT)
		self.assertEqual([row["code"] for row in cards["uncosted"]], [PLAIN])
		self.assertEqual([row["code"] for row in cards["customers"]], [self.data.nile, self.data.safa])
		self.assertEqual(cards["materials"][0]["code"], "RB-DMM-HERB")
		self.assertAlmostEqual(sum(row["cost"] for row in cards["materials"]), 4900 + 60, places=4)

	def test_reader_sees_only_permitted_customers(self):
		self.anise()
		self.anise(customer=self.data.safa)
		user = ensure_user("rb-margin@example.com", ("Sales Manager", "Accounts User", "Manufacturing User"))
		frappe.permissions.add_user_permission("Customer", self.data.safa, user, ignore_permissions=True)
		frappe.set_user(user)
		self.assertEqual([row["label"] for row in self.run_report(view="Customer").rows], [self.data.safa, "Total"])
		cards = report.get_rankings({"company": self.data.company, "fiscal_year": self.data.fiscal_year})
		self.assertEqual([row["code"] for row in cards["customers"]], [self.data.safa])

	def test_cards_need_the_role_of_the_report(self):
		frappe.set_user(ensure_user("rb-margin-sales@example.com", ("Sales User",)))
		with self.assertRaises(frappe.PermissionError):
			report.get_rankings({"company": self.data.company, "fiscal_year": self.data.fiscal_year})

	def test_content_field_is_found_by_label_or_taken_from_the_settings(self):
		fields = [frappe._dict(fieldname="custom_x", label="Item Content"), frappe._dict(fieldname="custom_y", label="Content Description")]
		meta = frappe._dict(fields=fields, has_field=lambda name: name in ("custom_x", "custom_y", "other"))
		get_meta, settings = frappe.get_meta, sales.get_settings
		frappe.get_meta = lambda *args, **kwargs: meta
		self.addCleanup(setattr, sales, "get_settings", settings)
		try:
			sales.get_settings = lambda: frappe._dict()
			self.assertEqual(sales.content_fields(), ("custom_x", "custom_y"))
			sales.get_settings = lambda: frappe._dict(item_content_field="other")
			self.assertEqual(sales.content_fields(), ("other", "custom_y"))
		finally:
			frappe.get_meta = get_meta
