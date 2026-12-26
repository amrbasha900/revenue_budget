import frappe
from frappe.tests.utils import FrappeTestCase

from revenue_budget.tests.utils import ROLES_SALES, ensure_user, make_budget, setup_master_data

BUDGET = "Customer Revenue Budget"
NILE_ONLY = "rb.import.nile@example.com"
HEADER = (
	"source_row_id,company,fiscal_year,budget_month,customer,customer_category,item_code,sales_channel,uom,planned_qty,"
	"currency,exchange_rate,planned_rate,discount_mode,discount_value,planned_return_quantity,source_value,source_value_basis"
)
# The January sample of the joint plan, with this site's test customers and items.
SAMPLE = [
	"SALE-01,,,2027-01,RB Test Nile,RB Test Category A,RB-ITEM-A,LOCAL,Nos,3500,EGP,1,21,UNIT_AMOUNT,1,0,70000,NET_EXCL_TAX",
	"SALE-02,,,2027-01,RB Test Safa,RB Test Category A,RB-ITEM-A,LOCAL,Nos,1500,EGP,1,21,UNIT_AMOUNT,1,0,30000,NET_EXCL_TAX",
	"SALE-03,,,2027-01,RB Test Nile,RB Test Category A,RB-ITEM-B,LOCAL,Nos,2000,EGP,1,21,UNIT_AMOUNT,1,0,40000,NET_EXCL_TAX",
	"SALE-04,,,2027-01,RB Test Safa,RB Test Category A,RB-ITEM-B,LOCAL,Nos,1500,EGP,1,22,UNIT_AMOUNT,2,0,30000,NET_EXCL_TAX",
]


def restrict(user, doctype, value):
	if not frappe.db.exists("User Permission", {"user": user, "allow": doctype, "for_value": value}):
		frappe.get_doc(
			{"doctype": "User Permission", "user": user, "allow": doctype, "for_value": value, "apply_to_all_doctypes": 1}
		).insert(ignore_permissions=True)


class TestRevenueBudgetImport(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.data = setup_master_data()
		ensure_user(NILE_ONLY, ROLES_SALES)
		restrict(NILE_ONLY, "Customer", cls.data.nile)
		if not frappe.db.exists("UOM", "RB Carton"):
			frappe.get_doc({"doctype": "UOM", "uom_name": "RB Carton"}).insert(ignore_permissions=True)
		item = frappe.get_doc("Item", "RB-ITEM-C")
		if not any(row.uom == "RB Carton" for row in item.uoms):
			item.append("uoms", {"uom": "RB Carton", "conversion_factor": 12})
			item.save(ignore_permissions=True)
		frappe.db.commit()  # nosemgrep: shared by the tests below

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def from_rows(self, rows, **values):
		content = "\n".join([values.pop("header", HEADER), *rows])
		file = frappe.get_doc(
			{"doctype": "File", "file_name": "rb-sales-test.csv", "content": content, "is_private": 1}
		).insert(ignore_permissions=True)
		return self.make(source_type="Excel File", file=file.file_url, **values)

	def make(self, **values):
		doc = frappe.new_doc("Revenue Budget Import")
		doc.update({"company": self.data.company, "fiscal_year": self.data.fiscal_year, "budget_month": "January"})
		doc.update(values)
		return doc.insert()

	def messages(self, doc):
		return [(row.row_no, row.column_name) for row in doc.errors]

	def test_sample_file_gives_the_agreed_totals(self):
		doc = self.from_rows(SAMPLE)
		doc.preview()
		self.assertEqual(doc.errors_count, 0, [row.message for row in doc.errors])
		self.assertEqual((doc.rows_count, doc.customers_count), (4, 2))
		self.assertEqual((doc.total_qty, doc.total_gross, doc.total_net), (8500, 180000, 170000))
		self.assertFalse(frappe.db.exists(BUDGET, {"import_batch": doc.name}))
		doc.apply()
		self.assertEqual(doc.status, "Applied")
		budgets = frappe.get_all(BUDGET, filters={"import_batch": doc.name}, fields=["name", "docstatus", "sales_channel", "total_net_revenue_base"])
		self.assertEqual(len(budgets), 2)
		self.assertEqual({row.docstatus for row in budgets}, {0})
		self.assertEqual({row.sales_channel for row in budgets}, {"Local"})
		self.assertEqual(sum(row.total_net_revenue_base for row in budgets), 170000)
		line = frappe.get_doc(BUDGET, budgets[0].name).items[0]
		self.assertEqual((line.discount_mode, line.discount_unit_amount), ("Unit Amount", 1))

	def test_same_content_is_not_imported_twice(self):
		first = self.from_rows(SAMPLE)
		first.preview()
		first.apply()
		# Same rows in another order are the same content.
		again = self.from_rows(list(reversed(SAMPLE)))
		again.preview()
		self.assertEqual(again.content_hash, first.content_hash)
		self.assertEqual(again.errors_count, 1)
		with self.assertRaises(frappe.ValidationError):
			again.apply()
		self.assertEqual(frappe.db.count(BUDGET, {"import_batch": ["in", (first.name, again.name)]}), 2)

	def test_changed_file_refreshes_drafts_and_keeps_line_identity(self):
		first = self.from_rows(SAMPLE)
		first.preview()
		first.apply()
		before = frappe.get_doc(BUDGET, first.budgets[0].budget)
		ids = {row.item_code: row.sales_row_id for row in before.items}
		changed = [SAMPLE[0].replace(",3500,", ",4000,").replace(",70000,", ",80000,"), *SAMPLE[1:]]
		second = self.from_rows(changed)
		second.preview()
		self.assertEqual(second.errors_count, 0, [row.message for row in second.errors])
		self.assertEqual({row.action for row in second.budgets}, {"Updated"})
		self.assertEqual(sum(row.old_net_base for row in second.budgets), 170000)
		second.apply()
		after = frappe.get_doc(BUDGET, before.name)
		self.assertEqual(after.total_net_revenue_base, before.total_net_revenue_base + 10000)
		self.assertEqual({row.item_code: row.sales_row_id for row in after.items}, ids)
		self.assertEqual(frappe.db.count(BUDGET, {"company": self.data.company, "budget_month": "January", "docstatus": 0}), 2)

	def test_bad_rows_are_listed_and_nothing_is_imported(self):
		rows = [
			SAMPLE[0],
			"SALE-02,,,2027-02,RB Test Safa,RB Test Category A,RB-ITEM-A,LOCAL,Nos,1500,EGP,1,21,UNIT_AMOUNT,1,0,30000,NET_EXCL_TAX",
			"SALE-03,,,2027-01,RB Test Nil,RB Test Category A,RB-ITEM-B,LOCAL,Nos,2000,EGP,1,21,UNIT_AMOUNT,1,0,40000,NET_EXCL_TAX",
			"SALE-04,,,2027-01,RB Test Safa,RB Test Category A,RB-NO-SUCH,LOCAL,Nos,1500,EGP,1,22,UNIT_AMOUNT,2,0,30000,NET_EXCL_TAX",
			"SALE-05,,,2027-01,RB Test Safa,RB Test Category A,RB-ITEM-B,LOCAL,Nos,abc,EGP,1,22,UNIT_AMOUNT,2,0,,",
			"SALE-06,,,2027-01,RB Test Safa,RB Test Category A,RB-ITEM-C,LOCAL,Nos,10,EGP,1,22,,2,0,,",
			"SALE-07,,,2027-01,RB Test Safa,RB Test Category A,RB-ITEM-D,LOCAL,Nos,10,EGP,1,22,PERCENT,10,0,220,NET_EXCL_TAX",
			"SALE-08,,,2027-01,RB Test Nile,RB Test Category A,RB-ITEM-A,LOCAL,Nos,10,EGP,1,22,PERCENT,0,0,220,GROSS",
			"SALE-09,,,2027-01,RB Test Nile,RB Test Category A,RB-ITEM-B,EXPORT,Nos,=1+1,EGP,1,22,PERCENT,0,0,,",
		]
		doc = self.from_rows(rows)
		doc.preview()
		found = self.messages(doc)
		for expected in (
			(3, "budget_month"), (4, "customer"), (5, "item_code"), (6, "planned_qty"), (7, "discount_mode"),
			(8, "source_value"), (9, "item_code"), (10, "planned_qty"),
		):
			self.assertIn(expected, found)
		self.assertNotIn(2, [row for row, _column in found])
		with self.assertRaises(frappe.ValidationError):
			doc.apply()
		self.assertFalse(frappe.db.exists(BUDGET, {"import_batch": doc.name}))

	def test_unit_conversion_keeps_the_line_value(self):
		doc = self.from_rows(
			["C-1,,,,RB Test Nile,RB Test Category A,RB-ITEM-C,LOCAL,RB Carton,10,EGP,1,240,PERCENT,0,0,2400,GROSS"]
		)
		doc.preview()
		self.assertEqual(doc.errors_count, 0, [row.message for row in doc.errors])
		doc.apply()
		line = frappe.get_doc(BUDGET, doc.budgets[0].budget).items[0]
		self.assertEqual((line.planned_qty, line.planned_rate, line.planned_gross_revenue), (120, 20, 2400))
		self.assertEqual((line.source_uom, line.source_qty, line.conversion_factor, line.uom), ("RB Carton", 10, 12, "Nos"))
		missing = self.from_rows(
			["C-2,,,,RB Test Safa,RB Test Category A,RB-ITEM-D,LOCAL,RB Carton,10,EGP,1,240,PERCENT,0,0,,"]
		)
		missing.preview()
		self.assertIn((2, "uom"), self.messages(missing))

	def test_export_channel_and_mixed_channel(self):
		doc = self.from_rows(
			["E-1,,,,RB Test Nile,RB Test Category A,RB-ITEM-A,EXPORT,Nos,10,USD,50,10,PERCENT,10,0,90,NET_EXCL_TAX"]
		)
		doc.preview()
		self.assertEqual(doc.errors_count, 0, [row.message for row in doc.errors])
		doc.apply()
		budget = frappe.get_doc(BUDGET, doc.budgets[0].budget)
		self.assertEqual((budget.is_export, budget.sales_channel, budget.total_net_revenue_base), (1, "Export", 4500))
		mixed = self.from_rows(
			[
				"M-1,,,,RB Test Safa,RB Test Category A,RB-ITEM-A,EXPORT,Nos,10,EGP,1,10,PERCENT,0,0,,",
				"M-2,,,,RB Test Safa,RB Test Category A,RB-ITEM-B,LOCAL,Nos,10,EGP,1,10,PERCENT,0,0,,",
			]
		)
		mixed.preview()
		self.assertIn("sales_channel", [row.column_name for row in mixed.errors])

	def test_approved_budget_is_never_overwritten(self):
		make_budget(self.data, customer=self.data.nile)
		doc = self.from_rows(SAMPLE)
		doc.preview()
		self.assertIn("customer", [row.column_name for row in doc.errors])
		with self.assertRaises(frappe.ValidationError):
			doc.apply()

	def test_restricted_user_cannot_import_other_customers(self):
		frappe.set_user(NILE_ONLY)
		doc = self.from_rows(SAMPLE)
		doc.preview()
		self.assertEqual({(row.row_no, row.column_name) for row in doc.errors}, {(3, "customer"), (5, "customer")})
		own = self.from_rows([SAMPLE[0], SAMPLE[2]])
		own.preview()
		self.assertEqual(own.errors_count, 0, [row.message for row in own.errors])
		own.apply()
		self.assertEqual(len(own.budgets), 1)

	def test_copy_previous_month_with_a_percentage(self):
		source = make_budget(
			self.data, customer=self.data.nile, month="January",
			items=[
				dict(item_code="RB-ITEM-A", planned_qty=33, planned_rate=10, planned_return_quantity=3),
				dict(item_code="RB-ITEM-B", planned_qty=50, planned_rate=20, planned_discount_percentage=10),
			],
		)
		doc = self.make(
			budget_month="February", source_type="Previous Month", source_fiscal_year=self.data.fiscal_year,
			source_month="January", qty_change_percent=5, rate_change_percent=10,
		)
		doc.preview()
		self.assertEqual(doc.errors_count, 0, [row.message for row in doc.errors])
		doc.apply()
		copy = frappe.get_doc(BUDGET, doc.budgets[0].budget)
		self.assertEqual((copy.docstatus, copy.budget_month, copy.budget_status, copy.revision_no), (0, "February", "Draft", 1))
		self.assertEqual(str(copy.period_start), "2027-02-01")
		lines = {row.item_code: row for row in copy.items}
		self.assertEqual((lines["RB-ITEM-A"].planned_qty, lines["RB-ITEM-A"].planned_rate), (35, 11))
		self.assertEqual((lines["RB-ITEM-B"].planned_qty, lines["RB-ITEM-B"].planned_rate), (53, 22))
		self.assertEqual(lines["RB-ITEM-B"].planned_discount_percentage, 10)
		# A new month is a new plan line: identities are not carried over.
		self.assertFalse({row.sales_row_id for row in copy.items} & {row.sales_row_id for row in source.items})
		self.assertFalse(copy.supersedes)

	def test_excel_file_reads_like_csv(self):
		from frappe.utils.xlsxutils import make_xlsx

		table = [HEADER.split(",")] + [
			[float(cell) if cell.replace(".", "").isdigit() else cell for cell in row.split(",")] for row in SAMPLE
		]
		file = frappe.get_doc(
			{"doctype": "File", "file_name": "rb-sales-test.xlsx", "content": make_xlsx(table, "Sales Plan").getvalue(), "is_private": 1}
		).insert(ignore_permissions=True)
		doc = self.make(source_type="Excel File", file=file.file_url)
		doc.preview()
		self.assertEqual(doc.errors_count, 0, [row.message for row in doc.errors])
		self.assertEqual((doc.total_qty, doc.total_net), (8500, 170000))
		self.assertEqual(doc.content_hash, self.from_rows(SAMPLE).preview()["content_hash"])

	def test_validation(self):
		with self.assertRaises(frappe.ValidationError):
			self.make(source_type="Excel File")
		with self.assertRaises(frappe.ValidationError):
			self.make(source_type="Previous Month", source_fiscal_year=self.data.fiscal_year, source_month="January")
		doc = self.from_rows(SAMPLE, header=HEADER.replace("planned_rate", "price"))
		doc.preview()
		self.assertEqual({row.column_name for row in doc.errors}, {"planned_rate", "price"})
