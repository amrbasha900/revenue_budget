import frappe
from frappe.tests.utils import FrappeTestCase

from revenue_budget.budget_utils import allocate, period_dates
from revenue_budget.tests.utils import (
	ROLES_SALES,
	SALES_REVIEWER,
	ensure_account,
	ensure_cost_center,
	ensure_user,
	item_default,
	make_brand,
	make_budget,
	make_change,
	review_sales,
	setup_master_data,
)


class TestCustomerRevenueBudget(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.data = setup_master_data()

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	# RB02: company identity, naming and the series guard
	def test_same_customer_and_month_in_two_companies(self):
		first = make_budget(self.data)
		second = make_budget(self.data, company=self.data.company_b, customer_category=self.data.category_b)
		self.assertNotEqual(first.name, second.name)
		self.assertNotEqual(first.series, second.series)
		self.assertIn("RBTA", first.name)
		self.assertIn("RBTB", second.name)
		self.assertTrue(first.name.endswith("-V1"))

	def test_new_budget_after_cancellation_takes_next_revision(self):
		first = make_budget(self.data)
		make_change(first, "Cancel Budget")
		again = make_budget(self.data)
		self.assertEqual(again.series, first.series)
		self.assertEqual(again.revision_no, 2)
		self.assertEqual(again.budget_status, "Active")
		self.assertEqual(frappe.db.get_value("Customer Revenue Budget", first.name, "budget_status"), "Cancelled")

	def test_only_one_draft_and_one_active_per_series(self):
		draft = make_budget(self.data, submit=False)
		with self.assertRaises(frappe.ValidationError):
			make_budget(self.data, submit=False)
		review_sales(draft)
		with self.assertRaises(frappe.ValidationError):
			make_budget(self.data, submit=False)
		active = frappe.get_all(
			"Customer Revenue Budget", {"series_key": draft.series_key, "budget_status": "Active"}, pluck="name"
		)
		self.assertEqual(active, [draft.name])

	def test_series_guard_blocks_a_second_activation(self):
		budget = make_budget(self.data, submit=False)
		frappe.db.set_value("Revenue Budget Series", budget.series, "active_budget", "SOME-OTHER-BUDGET")
		with self.assertRaises(frappe.ValidationError):
			review_sales(budget)

	def test_saved_author_cannot_approve_even_with_submit_permission(self):
		draft = make_budget(self.data, submit=False)
		draft.flags._reviewed_sale = True
		with self.assertRaises(frappe.PermissionError):
			draft.submit()
		self.assertFalse(frappe.db.get_value("Revenue Budget Series", draft.series, "active_budget"))
		saved = frappe.get_doc(draft.doctype, draft.name)
		self.assertEqual(saved.docstatus, 0)
		review_sales(saved)
		self.assertEqual((saved.budget_status, saved.modified_by), ("Active", SALES_REVIEWER))

	def test_reviewer_cannot_change_prices_during_approval(self):
		draft = make_budget(self.data, submit=False)
		draft.items[0].planned_rate += 1
		with self.assertRaises(frappe.ValidationError):
			review_sales(draft)
		self.assertEqual(frappe.db.get_value(draft.doctype, draft.name, "docstatus"), 0)

	def test_last_editor_also_needs_an_independent_reviewer(self):
		editor = ensure_user("rb.sales.editor@example.com", ROLES_SALES)
		draft = make_budget(self.data, submit=False)
		frappe.set_user(editor)
		draft.items[0].planned_qty += 1
		draft.save()
		with self.assertRaises(frappe.PermissionError):
			draft.submit()
		review_sales(frappe.get_doc(draft.doctype, draft.name))

	def test_legacy_budget_without_series_can_be_revised(self):
		budget = make_budget(self.data)
		# Simulate a budget created before the series guard existed.
		frappe.db.delete("Revenue Budget Series", {"name": budget.series})
		frappe.db.set_value("Customer Revenue Budget", budget.name, "series", None)
		request = make_change(budget, "Price Change", [dict(item_code="RB-ITEM-A", new_rate=12)])
		new = frappe.get_doc("Customer Revenue Budget", request.result_budget)
		self.assertEqual(new.revision_no, 2)
		self.assertEqual(frappe.db.get_value("Revenue Budget Series", new.series, "active_budget"), new.name)

	def test_period_follows_fiscal_year_dates(self):
		budget = make_budget(self.data, month="March")
		self.assertEqual(str(budget.period_start), "2027-03-01")
		self.assertEqual(str(budget.period_end), "2027-03-31")
		start, end = period_dates(self.data.fiscal_year, "February")
		self.assertEqual((str(start), str(end)), ("2027-02-01", "2027-02-28"))

	# RB03: net definitions
	def test_returns_and_final_net(self):
		budget = make_budget(
			self.data,
			exchange_rate=2,
			items=[
				dict(item_code="RB-ITEM-A", planned_qty=100, planned_rate=100, planned_discount_percentage=10, planned_return_quantity=5),
				dict(item_code="RB-ITEM-B", planned_qty=10, planned_rate=50),
			],
		)
		line = budget.items[0]
		self.assertEqual(line.planned_net_revenue_base, 18000)
		self.assertEqual(line.planned_return_amount * 2, 900)
		self.assertEqual(line.planned_final_net_revenue_base, 17100)
		plain = budget.items[1]
		self.assertEqual(plain.planned_discount_amount, 0)
		self.assertEqual(plain.planned_final_net_revenue_base, 1000)
		self.assertEqual(budget.total_final_net_revenue_base, 18100)
		self.assertEqual(budget.total_net_revenue_base, 19000)
		self.assertEqual(budget.total_qty, 110)

	def test_return_above_quantity_is_rejected(self):
		with self.assertRaises(frappe.ValidationError):
			make_budget(self.data, items=[dict(item_code="RB-ITEM-A", planned_qty=1, planned_rate=10, planned_return_quantity=99)])

	def test_unit_amount_discount_is_exact(self):
		budget = make_budget(
			self.data,
			items=[dict(item_code="RB-ITEM-A", planned_qty=3500, planned_rate=21, discount_mode="Unit Amount", discount_unit_amount=1)],
		)
		line = budget.items[0]
		self.assertEqual(line.planned_gross_revenue, 73500)
		self.assertEqual(line.planned_discount_amount, 3500)
		self.assertEqual(line.planned_net_revenue, 70000)
		self.assertAlmostEqual(line.planned_discount_percentage, 100 / 21, places=5)

	def test_percent_mode_is_unchanged(self):
		budget = make_budget(
			self.data, items=[dict(item_code="RB-ITEM-A", planned_qty=3500, planned_rate=21, planned_discount_percentage=4.762)]
		)
		self.assertEqual(budget.items[0].discount_mode, "Percent")
		self.assertEqual(budget.items[0].planned_net_revenue, 69999.93)

	# Channel and snapshots
	def test_channel_comes_from_is_export(self):
		local = make_budget(self.data)
		export = make_budget(self.data, customer=self.data.safa, is_export=1)
		self.assertEqual(local.sales_channel, "Local")
		self.assertEqual(export.sales_channel, "Export")
		# The same item is planned for a local and an export customer at different prices (RB05).
		request = make_change(export, "Price Change", [dict(item_code="RB-ITEM-A", new_rate=30)])
		revised = frappe.get_doc("Customer Revenue Budget", request.result_budget)
		self.assertEqual(revised.sales_channel, "Export")
		self.assertEqual(revised.is_export, 1)
		local.reload()
		self.assertEqual(local.budget_status, "Active")
		self.assertEqual(local.items[0].planned_rate, 10)

	def test_duplicate_item_is_rejected(self):
		with self.assertRaises(frappe.ValidationError):
			make_budget(
				self.data,
				items=[dict(item_code="RB-ITEM-A", planned_qty=1, planned_rate=1), dict(item_code="RB-ITEM-A", planned_qty=2, planned_rate=1)],
			)

	def test_category_of_another_company_is_rejected(self):
		with self.assertRaises(frappe.ValidationError):
			make_budget(self.data, customer_category=self.data.category_b)

	def test_sales_row_id_is_unique_in_the_company_month(self):
		first = make_budget(self.data, items=[dict(item_code="RB-ITEM-A", planned_qty=1, planned_rate=1, sales_row_id="SALE-01")])
		self.assertEqual(first.items[0].sales_row_id, "SALE-01")
		with self.assertRaises(frappe.ValidationError):
			make_budget(
				self.data, customer=self.data.safa,
				items=[dict(item_code="RB-ITEM-A", planned_qty=1, planned_rate=1, sales_row_id="SALE-01")],
			)

	def test_item_defaults_prefer_item_then_item_group(self):
		company = self.data.company
		cost_center = frappe.db.get_value("Cost Center", {"company": company, "is_group": 0}, "name")
		account = frappe.db.get_value("Account", {"company": company, "is_group": 0, "root_type": "Income"}, "name")
		group = frappe.db.get_value("Item", "RB-ITEM-C", "item_group")
		group_doc = frappe.get_doc("Item Group", group)
		group_doc.append("item_group_defaults", item_default(company, selling_cost_center=cost_center, income_account=account))
		group_doc.save(ignore_permissions=True)
		budget = make_budget(self.data, submit=False, items=[dict(item_code="RB-ITEM-C", planned_qty=1, planned_rate=10)])
		self.assertEqual(budget.items[0].product_cost_center, cost_center)
		self.assertEqual(budget.items[0].income_account, account)

	def defaults_of(self, company, number):
		"""A selling cost center and an income account of their own for one source of defaults."""
		return {
			"selling_cost_center": ensure_cost_center(company, number, f"RB Center {number}"),
			"income_account": ensure_account(company, f"RB Income {number}", "Income"),
		}

	def resolved(self, item_code="RB-ITEM-C", **head):
		budget = make_budget(self.data, submit=False, items=[dict(item_code=item_code, planned_qty=1, planned_rate=10)], **head)
		return {"selling_cost_center": budget.items[0].product_cost_center, "income_account": budget.items[0].income_account}

	def test_brand_defaults_are_used_when_item_and_group_have_none(self):
		of_brand = self.defaults_of(self.data.company, "8003")
		make_brand("RB Brand", ["RB-ITEM-C"], {self.data.company: of_brand})
		self.assertEqual(self.resolved(), of_brand)

	def test_item_then_item_group_win_over_the_brand(self):
		company = self.data.company
		of_item, of_group, of_brand = (self.defaults_of(company, number) for number in ("8001", "8002", "8003"))
		make_brand("RB Brand", ["RB-ITEM-C"], {company: of_brand})
		group = frappe.get_doc("Item Group", frappe.db.get_value("Item", "RB-ITEM-C", "item_group"))
		group.append("item_group_defaults", item_default(company, **of_group))
		group.save(ignore_permissions=True)
		self.assertEqual(self.resolved(), of_group)
		item = frappe.get_doc("Item", "RB-ITEM-C")
		item.append("item_defaults", item_default(company, **of_item))
		item.save(ignore_permissions=True)
		self.assertEqual(self.resolved(customer=self.data.safa), of_item)

	def test_account_from_the_item_and_cost_center_from_the_brand(self):
		company = self.data.company
		of_item, of_brand = self.defaults_of(company, "8001"), self.defaults_of(company, "8003")
		make_brand("RB Brand", ["RB-ITEM-C"], {company: of_brand})
		item = frappe.get_doc("Item", "RB-ITEM-C")
		item.append("item_defaults", item_default(company, income_account=of_item["income_account"]))
		item.save(ignore_permissions=True)
		self.assertEqual(
			self.resolved(),
			{"selling_cost_center": of_brand["selling_cost_center"], "income_account": of_item["income_account"]},
		)

	def test_one_brand_with_different_defaults_for_two_companies(self):
		first, second = self.data.company, self.data.company_b
		of_first, of_second = self.defaults_of(first, "8003"), self.defaults_of(second, "8003")
		make_brand("RB Brand", ["RB-ITEM-C"], {first: of_first, second: of_second})
		self.assertNotEqual(of_first, of_second)
		self.assertEqual(self.resolved(), of_first)
		self.assertEqual(self.resolved(company=second, customer_category=self.data.category_b), of_second)

	def test_brand_order_matches_the_sales_invoice(self):
		"""ERPNext resolves the same values for an invoice line whose cost center comes from the brand."""
		from erpnext.stock.get_item_details import get_item_details

		company = self.data.company
		of_brand = self.defaults_of(company, "8003")
		make_brand("RB Brand", ["RB-ITEM-C"], {company: of_brand})
		line = get_item_details(
			{
				"item_code": "RB-ITEM-C", "company": company, "customer": self.data.nile, "doctype": "Sales Invoice",
				"currency": "EGP", "conversion_rate": 1, "plc_conversion_rate": 1, "price_list_currency": "EGP",
				"transaction_date": "2027-01-15", "qty": 1, "ignore_pricing_rule": 1,
			}
		)
		self.assertEqual(
			self.resolved(), {"selling_cost_center": line.get("cost_center"), "income_account": line.get("income_account")}
		)

	def test_approved_budget_and_its_revision_ignore_a_later_brand_default(self):
		of_old, of_new = self.defaults_of(self.data.company, "8003"), self.defaults_of(self.data.company, "8004")
		brand = make_brand("RB Brand", ["RB-ITEM-C"], {self.data.company: of_old})
		budget = make_budget(self.data, items=[dict(item_code="RB-ITEM-C", planned_qty=1, planned_rate=10)])
		brand.brand_defaults[0].update(of_new)
		brand.save(ignore_permissions=True)
		request = make_change(budget, "Price Change", [dict(item_code="RB-ITEM-C", new_rate=12)])
		for name in (budget.name, request.result_budget):
			line = frappe.get_doc("Customer Revenue Budget", name).items[0]
			self.assertEqual((line.product_cost_center, line.income_account), tuple(of_old.values()))

	def test_submitted_budget_is_immutable(self):
		budget = make_budget(self.data)
		budget.exchange_rate = 3
		with self.assertRaises(frappe.ValidationError):
			budget.save()


class TestAllocation(FrappeTestCase):
	def test_largest_remainder_keeps_the_total(self):
		shares = allocate(6000, [("a", 70000), ("b", 30000), ("c", 40000), ("d", 30000)])
		self.assertEqual(round(sum(shares.values()), 2), 6000)
		self.assertEqual(shares, {"a": 2470.59, "b": 1058.82, "c": 1411.77, "d": 1058.82})

	def test_zero_and_negative_totals(self):
		self.assertEqual(allocate(0, [("a", 1)]), {"a": 0.0})
		self.assertEqual(allocate(-10, [("a", 1), ("b", 1)]), {"a": -5.0, "b": -5.0})
