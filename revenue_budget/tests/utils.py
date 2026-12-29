"""Master data and builders shared by the revenue budget tests."""

import copy

import frappe
from frappe.utils import getdate

COMPANY_A = "RB Test Company A"
COMPANY_B = "RB Test Company B"
ROLES_SALES = ("Sales Manager", "Sales User", "Accounts User")
SALES_REVIEWER = "rb.sales.reviewer@example.com"


def ensure_fiscal_year(date="2027-01-15"):
	name = frappe.db.sql(
		"select name from `tabFiscal Year` where %s between year_start_date and year_end_date and disabled=0 limit 1",
		date,
	)
	if name:
		return name[0][0]
	year = getdate(date).year
	doc = frappe.get_doc(
		{
			"doctype": "Fiscal Year",
			"year": str(year),
			"year_start_date": f"{year}-01-01",
			"year_end_date": f"{year}-12-31",
		}
	).insert(ignore_permissions=True)
	return doc.name


def ensure_company(name, abbr):
	if not frappe.db.exists("Company", name):
		# A site without the setup wizard lacks the records ERPNext expects when creating a company.
		if not frappe.db.exists("Warehouse Type", "Transit"):
			frappe.get_doc({"doctype": "Warehouse Type", "name": "Transit"}).insert(ignore_permissions=True)
		frappe.get_doc(
			{
				"doctype": "Company",
				"company_name": name,
				"abbr": abbr,
				"default_currency": "EGP",
				"country": "Egypt",
			}
		).insert(ignore_permissions=True)
	return name


def ensure_customer(name):
	if not frappe.db.exists("Customer", name):
		frappe.get_doc(
			{
				"doctype": "Customer",
				"customer_name": name,
				"customer_type": "Company",
				"customer_group": frappe.db.get_value("Customer Group", {"is_group": 0}, "name"),
				"territory": frappe.db.get_value("Territory", {"is_group": 0}, "name"),
			}
		).insert(ignore_permissions=True)
	return name


def ensure_item(code, item_group=None, must_be_whole=None):
	if not frappe.db.exists("UOM", "Nos"):
		frappe.get_doc({"doctype": "UOM", "uom_name": "Nos", "must_be_whole_number": 1}).insert(ignore_permissions=True)
	if not frappe.db.exists("Item", code):
		frappe.get_doc(
			{
				"doctype": "Item",
				"item_code": code,
				"item_name": code,
				"item_group": item_group or frappe.db.get_value("Item Group", {"is_group": 0}, "name", order_by="creation asc, name asc"),
				"stock_uom": "Nos",
				"is_stock_item": 1,
			}
		).insert(ignore_permissions=True)
	return code


def make_brand(name, item_codes, defaults):
	"""A brand with one defaults row for each company, set on the items."""
	brand = frappe.get_doc(
		{"doctype": "Brand", "brand": name, "brand_defaults": [item_default(company, **values) for company, values in defaults.items()]}
	).insert(ignore_permissions=True)
	for code in item_codes:
		item = frappe.get_doc("Item", code)
		item.brand = brand.name
		item.save(ignore_permissions=True)
	return brand


def ensure_price_list(name, currency="EGP", buying=1):
	if not frappe.db.exists("Price List", name):
		frappe.get_doc(
			{"doctype": "Price List", "price_list_name": name, "currency": currency, "buying": buying, "selling": 0 if buying else 1, "enabled": 1}
		).insert(ignore_permissions=True)
	return name


def set_price(price_list, item_code, rate, **more):
	return frappe.get_doc(
		{"doctype": "Item Price", "price_list": price_list, "item_code": item_code, "price_list_rate": rate, **more}
	).insert(ignore_permissions=True)


def make_bom(item_code, materials, quantity=1, company=COMPANY_A, price_list="RB BOM Prices"):
	"""A submitted default BOM costed from its own price list: materials is a list of (item, qty per `quantity`, rate)."""
	ensure_price_list(price_list)
	for code, _qty, rate in materials:
		set_price(price_list, code, rate)
	bom = frappe.get_doc(
		{
			"doctype": "BOM", "item": item_code, "company": company, "quantity": quantity, "is_default": 1, "is_active": 1,
			"currency": "EGP", "rm_cost_as_per": "Price List", "buying_price_list": price_list, "plc_conversion_rate": 1,
			"items": [{"item_code": code, "qty": qty} for code, qty, _rate in materials],
		}
	).insert(ignore_permissions=True)
	bom.submit()
	return bom


def ensure_category(title, company):
	if not frappe.db.exists("Revenue Budget Customer Category", title):
		frappe.get_doc(
			{"doctype": "Revenue Budget Customer Category", "tilte": title, "company": company}
		).insert(ignore_permissions=True)
	return title


def ensure_user(email, roles):
	if not frappe.db.exists("User", email):
		user = frappe.get_doc(
			{"doctype": "User", "email": email, "first_name": email.split("@")[0], "send_welcome_email": 0}
		).insert(ignore_permissions=True)
	else:
		user = frappe.get_doc("User", email)
	# The users are shared and committed, so a role another test class added must not leak into this one.
	extra = [row.role for row in user.roles if row.role not in roles]
	if extra:
		user.remove_roles(*extra)
	user.add_roles(*roles)
	return email


def setup_master_data():
	"""Create the shared records once and commit them, so each test can roll back its own work."""
	frappe.set_user("Administrator")
	data = frappe._dict()
	data.fiscal_year = ensure_fiscal_year("2027-01-15")
	data.company = ensure_company(COMPANY_A, "RBTA")
	data.company_b = ensure_company(COMPANY_B, "RBTB")
	data.category = ensure_category("RB Test Category A", data.company)
	data.category_b = ensure_category("RB Test Category B", data.company_b)
	data.nile = ensure_customer("RB Test Nile")
	data.safa = ensure_customer("RB Test Safa")
	for code in ("RB-ITEM-A", "RB-ITEM-B", "RB-ITEM-C", "RB-ITEM-D"):
		ensure_item(code)
	ensure_user(SALES_REVIEWER, ROLES_SALES)
	frappe.db.commit()  # nosemgrep: test master data must survive the per-test rollback
	return data


def review_sales(doc, reviewer=SALES_REVIEWER, *, bulk=False):
	"""Use a real, separately authorised reviewer, restoring the caller even after a refused review."""
	previous = frappe.session.user
	try:
		frappe.set_user(reviewer)
		return doc.apply() if bulk else doc.submit()
	finally:
		frappe.set_user(previous)


def make_budget(data, customer=None, month="January", items=None, submit=True, **head):
	doc = frappe.new_doc("Customer Revenue Budget")
	doc.update(
		{
			"company": head.pop("company", data.company),
			"customer": customer or data.nile,
			"customer_category": head.pop("customer_category", data.category),
			"fiscal_year": data.fiscal_year,
			"budget_month": month,
			"currency": "EGP",
			"exchange_rate": 1,
		}
	)
	doc.update(head)
	for item in items or [
		dict(item_code="RB-ITEM-A", planned_qty=100, planned_rate=10, planned_discount_percentage=10, planned_return_quantity=5),
		dict(item_code="RB-ITEM-B", planned_qty=50, planned_rate=20, planned_return_quantity=3),
	]:
		doc.append("items", item)
	doc.insert()
	if submit:
		review_sales(doc)
	return doc


def make_change(budget, change_type, details=None, submit=True, **head):
	doc = frappe.new_doc("Revenue Budget Change Request")
	doc.update({"budget": budget.name if hasattr(budget, "name") else budget, "change_type": change_type, "reason": "test"})
	doc.update(head)
	for row in details or []:
		doc.append("details", row)
	doc.insert()
	if submit:
		review_sales(doc)
	return doc


def ensure_account(company, name, root_type="Expense"):
	abbr = frappe.get_cached_value("Company", company, "abbr")
	full = f"{name} - {abbr}"
	if not frappe.db.exists("Account", full):
		parent = frappe.db.get_value("Account", {"company": company, "root_type": root_type, "is_group": 1}, "name", order_by="lft desc")
		frappe.get_doc(
			{"doctype": "Account", "account_name": name, "company": company, "parent_account": parent, "root_type": root_type}
		).insert(ignore_permissions=True)
	return full


def item_default(company, **values):
	"""A defaults row that is valid on a site whose default warehouse belongs to another company."""
	return {
		"company": company,
		"default_warehouse": frappe.db.get_value("Warehouse", {"company": company, "is_group": 0}, "name"),
		**values,
	}


def ensure_cost_center(company, number, name):
	found = frappe.db.get_value("Cost Center", {"company": company, "cost_center_number": number})
	if found:
		return found
	parent = frappe.db.get_value("Cost Center", {"company": company, "is_group": 1}, "name")
	return frappe.get_doc(
		{"doctype": "Cost Center", "cost_center_name": name, "cost_center_number": number, "company": company, "parent_cost_center": parent}
	).insert(ignore_permissions=True).name


# The January 2027 sample of the joint plan: 5 origins and 14 shares that total 34,000.
SAMPLE_TOTALS = [
	["line_id", "source_ref", "account", "original_cost_center", "financial_cost_center", "cost_type", "treatment", "monthly_amount", "retained_amount", "retained_reason", "retained_destination"],
	["LABOR", "TEST-LABOR", "RB Labor - RBTA", "1001", "1001", "LABOR", "ELIGIBLE_CONVERSION", 11000, 0, "", ""],
	["POWER", "TEST-POWER", "RB Power - RBTA", "1001", "1001", "POWER", "ELIGIBLE_CONVERSION", 7000, 0, "", ""],
	["DEPRECIATION", "TEST-DEPRECIATION", "RB Depreciation - RBTA", "1001", "1001", "DEP", "ELIGIBLE_CONVERSION", 4000, 0, "", ""],
	["FREIGHT", "TEST-FREIGHT", "RB Freight - RBTA", "3001", "3001", "FREIGHT", "SELLING", 8000, 0, "", ""],
	["COMMISSION", "TEST-COMMISSION", "RB Commission - RBTA", "3001", "3001", "COMMISSION", "SELLING", 4000, 0, "", ""],
]
SAMPLE_SHARES = [
	["share_id", "source_line_id", "item_code", "amount", "stock_uom", "quantity_basis", "quantity", "receiving_cost_center", "sales_row_id", "customer", "sales_channel"],
	["LABOR-1", "LABOR", "RB-ITEM-A", 6600, "Nos", "GOOD_OUTPUT", 5000, "7101", "", "", ""],
	["LABOR-2", "LABOR", "RB-ITEM-B", 4400, "Nos", "GOOD_OUTPUT", 3500, "7101", "", "", ""],
	["POWER-1", "POWER", "RB-ITEM-A", 4000, "Nos", "GOOD_OUTPUT", 5000, "7101", "", "", ""],
	["POWER-2", "POWER", "RB-ITEM-B", 3000, "Nos", "GOOD_OUTPUT", 3500, "7101", "", "", ""],
	["DEPRECIATION-1", "DEPRECIATION", "RB-ITEM-A", 2400, "Nos", "GOOD_OUTPUT", 5000, "7101", "", "", ""],
	["DEPRECIATION-2", "DEPRECIATION", "RB-ITEM-B", 1600, "Nos", "GOOD_OUTPUT", 3500, "7101", "", "", ""],
	["FREIGHT-1", "FREIGHT", "RB-ITEM-A", 3500, "Nos", "DIRECT_SALE", 3500, "7101", "SALE-01", "RB Test Nile", "LOCAL"],
	["FREIGHT-2", "FREIGHT", "RB-ITEM-A", 1500, "Nos", "DIRECT_SALE", 1500, "7101", "SALE-02", "RB Test Safa", "LOCAL"],
	["FREIGHT-3", "FREIGHT", "RB-ITEM-B", 2000, "Nos", "DIRECT_SALE", 2000, "7101", "SALE-03", "RB Test Nile", "LOCAL"],
	["FREIGHT-4", "FREIGHT", "RB-ITEM-B", 1000, "Nos", "DIRECT_SALE", 1500, "7101", "SALE-04", "RB Test Safa", "LOCAL"],
	["COMMISSION-1", "COMMISSION", "RB-ITEM-A", 1750, "Nos", "DIRECT_SALE", 3500, "7101", "SALE-01", "RB Test Nile", "LOCAL"],
	["COMMISSION-2", "COMMISSION", "RB-ITEM-A", 750, "Nos", "DIRECT_SALE", 1500, "7101", "SALE-02", "RB Test Safa", "LOCAL"],
	["COMMISSION-3", "COMMISSION", "RB-ITEM-B", 1000, "Nos", "DIRECT_SALE", 2000, "7101", "SALE-03", "RB Test Nile", "LOCAL"],
	["COMMISSION-4", "COMMISSION", "RB-ITEM-B", 500, "Nos", "DIRECT_SALE", 1500, "7101", "SALE-04", "RB Test Safa", "LOCAL"],
]
SAMPLE_MATERIALS = {"RB-ITEM-A": (7.6, 1.8), "RB-ITEM-B": (25000 / 3500, 6000 / 3500)}


def idle_power(destination="Period expense"):
	"""The sample totals with 7,500 of power, of which 500 is idle capacity kept out of the product cost."""
	totals = copy.deepcopy(SAMPLE_TOTALS)
	totals[2][7:] = [7500, 500, "Idle capacity approved by finance", destination]
	return totals


def setup_cost_master_data(data):
	"""Accounts and cost centers of the sample, with the product line as the items' selling cost center."""
	company = data.company
	for name in ("RB Labor", "RB Power", "RB Depreciation", "RB Freight", "RB Commission"):
		ensure_account(company, name)
	data.income_account = ensure_account(company, "RB Sales", "Income")
	data.factory = ensure_cost_center(company, "1001", "RB Factory")
	data.selling = ensure_cost_center(company, "3001", "RB Local Selling")
	data.product_line = ensure_cost_center(company, "7101", "RB Herbs")
	for code in ("RB-ITEM-A", "RB-ITEM-B"):
		item = frappe.get_doc("Item", code)
		row = next((row for row in item.item_defaults if row.company == company), None) or item.append("item_defaults", item_default(company))
		if row.selling_cost_center != data.product_line or row.income_account != data.income_account:
			row.selling_cost_center, row.income_account = data.product_line, data.income_account
			item.save(ignore_permissions=True)
	frappe.db.commit()  # nosemgrep: test master data must survive the per-test rollback
	return data


def make_sample_sales(data, month="January"):
	"""The four sample sales lines: 8,500 units, gross 180,000, net 170,000."""
	rows = {
		data.nile: [("SALE-01", "RB-ITEM-A", 3500, 21, 1), ("SALE-03", "RB-ITEM-B", 2000, 21, 1)],
		data.safa: [("SALE-02", "RB-ITEM-A", 1500, 21, 1), ("SALE-04", "RB-ITEM-B", 1500, 22, 2)],
	}
	return [
		make_budget(
			data, customer=customer, month=month,
			items=[
				dict(sales_row_id=row_id, item_code=item, planned_qty=qty, planned_rate=rate, discount_mode="Unit Amount", discount_unit_amount=discount)
				for row_id, item, qty, rate, discount in lines
			],
		)
		for customer, lines in rows.items()
	]


def make_cost_plan(data, month="January", totals=None, shares=None, materials=None, submit=True, approver=None, **head):
	plan = frappe.new_doc("Item Cost Plan")
	plan.update({"company": data.company, "fiscal_year": data.fiscal_year, "budget_month": month})
	plan.update(head)
	for item_code, (raw, pack) in (SAMPLE_MATERIALS if materials is None else materials).items():
		plan.append("items", {"item_code": item_code, "material_source": "Manual", "raw_unit_cost": raw, "pack_unit_cost": pack, "material_reason": "Approved standard cost sheet"})
	plan.insert()
	plan.load_tables(totals or SAMPLE_TOTALS, shares or SAMPLE_SHARES)
	if submit:
		frappe.db.set_single_value("Revenue Budget Settings", "allow_cost_plan_self_approval", 0 if approver else 1)
		if approver:
			frappe.set_user(approver)
		plan = frappe.get_doc("Item Cost Plan", plan.name)
		plan.submit()
		frappe.set_user("Administrator")
	return plan


def export_sample_for_qa(path="/tmp/rb_observed.csv"):
	"""Build the January sample, export it in the QA pack layout, and roll everything back.

	bench --site <test site> execute revenue_budget.tests.utils.export_sample_for_qa
	"""
	from revenue_budget import qa_export

	data = setup_cost_master_data(setup_master_data())
	try:
		make_sample_sales(data)
		make_cost_plan(data)
		names = {"RB-ITEM-A": "H0015", "RB-ITEM-B": "H1029", data.nile: "NILE", data.safa: "SAFA"}
		return qa_export.write_csv(path, data.company, data.fiscal_year, "January", names)
	finally:
		frappe.db.rollback()
