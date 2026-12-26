import frappe
from frappe.tests.utils import FrappeTestCase

from revenue_budget.commercial_forecast import _year, forecast
from revenue_budget.tests.utils import ensure_fiscal_year, make_budget, make_change, setup_master_data

BUDGET = "Customer Revenue Budget"


def make_plan(data, fiscal_year, rules, tiers=(), lag=2, submit=True, **head):
	plan = frappe.new_doc("Revenue Commercial Plan")
	plan.update(
		{
			"company": data.company, "customer": head.pop("customer", data.nile), "fiscal_year": fiscal_year,
			"customer_category": data.category, "debt_age_months": lag, "revision_no": 1, "currency": "EGP",
		}
	)
	plan.update(head)
	for rule in rules:
		plan.append(
			"discount_rules",
			{
				"rule_title": rule.get("rule_code"), "base_type": "After Item Discount", "scope_type": "All Items",
				"from_month": "January", "to_month": "December", "settlement_type": "With Sales Collection", **rule,
			},
		)
	for tier in tiers:
		plan.append("tier_rules", tier)
	plan.insert()
	if submit:
		plan.submit()
	return plan


class TestCommercialLines(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.data = setup_master_data()
		cls.fy_2026 = ensure_fiscal_year("2026-06-15")
		frappe.db.commit()  # nosemgrep: shared fiscal year

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def line(self, budget, item_code):
		return frappe.db.get_value(
			"Revenue Budget Item", {"parent": budget, "item_code": item_code},
			["commercial_discount_amount", "planned_final_net_revenue", "planned_final_net_revenue_base"], as_dict=True,
		)

	def test_rb08_foreign_sale_agreement_discount_and_collection_month(self):
		"""December 2026: 100 x 10 USD, 10% line discount, rate 50, 2% agreement, collected in February."""
		data = self.data
		data_2026 = frappe._dict(data, fiscal_year=self.fy_2026)
		budget = make_budget(
			data_2026, month="December", currency="USD", exchange_rate=50,
			items=[dict(item_code="RB-ITEM-A", planned_qty=100, planned_rate=10, planned_discount_percentage=10)],
		)
		self.assertEqual(budget.total_net_revenue_base, 45000)
		make_plan(data_2026, self.fy_2026, [dict(rule_code="AGR2", calculation_type="Percentage", percentage=2)])
		line = self.line(budget.name, "RB-ITEM-A")
		# 2% of 45,000 is 900 in company currency, 18 USD on the line.
		self.assertEqual((line.commercial_discount_amount, line.planned_final_net_revenue_base), (18, 44100))
		make_plan(data, data.fiscal_year, [dict(rule_code="AGR2", calculation_type="Percentage", percentage=2)])
		result = forecast(data.company, data.nile, 2027)
		february = result["rows"][1]
		self.assertEqual(february["collections_prior_year"], 45000)
		self.assertEqual(february["discount_on_collection"], 900)
		self.assertEqual(february["expected_net_collection"], 44100)
		# The sale stays in December 2026; only the cash moves.
		self.assertEqual(result["rows"][0]["gross_sales"], 0)

	def test_discount_is_shared_on_eligible_lines_with_exact_total(self):
		data = self.data
		budget = make_budget(
			data,
			items=[
				dict(item_code="RB-ITEM-A", planned_qty=1, planned_rate=33.33),
				dict(item_code="RB-ITEM-B", planned_qty=1, planned_rate=33.33),
				dict(item_code="RB-ITEM-C", planned_qty=1, planned_rate=33.34),
				dict(item_code="RB-ITEM-D", planned_qty=1, planned_rate=500),
			],
		)
		group = frappe.db.get_value("Item", "RB-ITEM-A", "item_group")
		make_plan(
			data, data.fiscal_year,
			[
				dict(rule_code="FIX", calculation_type="Fixed Amount", fixed_amount=10, fixed_frequency="Monthly",
					scope_type="Item", item_code="RB-ITEM-D", from_month="January", to_month="January"),
				dict(rule_code="PCT", calculation_type="Percentage", percentage=1, scope_type="Item Group", item_group=group,
					from_month="January", to_month="January"),
			],
		)
		lines = {code: self.line(budget.name, code) for code in ("RB-ITEM-A", "RB-ITEM-B", "RB-ITEM-C", "RB-ITEM-D")}
		# 1% of 600.00 is 6.00, shared by net value; item D also carries its own fixed 10.
		self.assertEqual(round(sum(row.commercial_discount_amount for row in lines.values()), 2), 16)
		self.assertEqual(lines["RB-ITEM-D"].commercial_discount_amount, 15)
		header = frappe.db.get_value(BUDGET, budget.name, ["total_commercial_discount", "total_final_net_revenue_base", "total_net_revenue_base"], as_dict=True)
		self.assertEqual((header.total_commercial_discount, header.total_final_net_revenue_base), (16, 584))
		# The historical net keeps its meaning.
		self.assertEqual(header.total_net_revenue_base, 600)

	def test_new_month_recalculates_the_year_tier(self):
		data = self.data
		january = make_budget(data, month="January", items=[dict(item_code="RB-ITEM-A", planned_qty=90, planned_rate=10)])
		make_plan(
			data, data.fiscal_year,
			[dict(rule_code="TIER", calculation_type="Tiered", target_period="Annual", tier_method="Whole Band")],
			tiers=[
				dict(rule_code="TIER", min_sales=0, max_sales=1000, discount_percentage=0),
				dict(rule_code="TIER", min_sales=1000, max_sales=0, discount_percentage=5),
			],
		)
		self.assertEqual(self.line(january.name, "RB-ITEM-A").commercial_discount_amount, 0)
		february = make_budget(data, month="February", items=[dict(item_code="RB-ITEM-A", planned_qty=10, planned_rate=10)])
		# The year reaches 1,000, so both months now carry 5%.
		self.assertEqual(self.line(january.name, "RB-ITEM-A").commercial_discount_amount, 45)
		self.assertEqual(self.line(february.name, "RB-ITEM-A").commercial_discount_amount, 5)
		revised = make_change(february, "Quantity Change", [dict(item_code="RB-ITEM-A", new_qty=5)])
		self.assertEqual(self.line(january.name, "RB-ITEM-A").commercial_discount_amount, 0)
		self.assertEqual(self.line(revised.result_budget, "RB-ITEM-A").commercial_discount_amount, 0)

	def test_fiscal_year_limits_are_stated(self):
		self.assertEqual(_year(self.data.fiscal_year), 2027)
		if not frappe.db.exists("Fiscal Year", "RB-FY-JUL-2031"):
			frappe.get_doc(
				{"doctype": "Fiscal Year", "year": "RB-FY-JUL-2031", "year_start_date": "2031-07-01", "year_end_date": "2032-06-30"}
			).insert(ignore_permissions=True)
		with self.assertRaisesRegex(frappe.ValidationError, "1 January"):
			_year("RB-FY-JUL-2031")
