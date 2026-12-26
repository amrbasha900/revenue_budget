"""Master data and builders shared by the revenue budget tests."""

import frappe
from frappe.utils import getdate

COMPANY_A = "RB Test Company A"
COMPANY_B = "RB Test Company B"
ROLES_SALES = ("Sales Manager", "Sales User", "Accounts User")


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
				"item_group": item_group or frappe.db.get_value("Item Group", {"is_group": 0}, "name"),
				"stock_uom": "Nos",
				"is_stock_item": 1,
			}
		).insert(ignore_permissions=True)
	return code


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
	frappe.db.commit()  # nosemgrep: test master data must survive the per-test rollback
	return data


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
		doc.submit()
	return doc


def make_change(budget, change_type, details=None, submit=True, **head):
	doc = frappe.new_doc("Revenue Budget Change Request")
	doc.update({"budget": budget.name if hasattr(budget, "name") else budget, "change_type": change_type, "reason": "test"})
	doc.update(head)
	for row in details or []:
		doc.append("details", row)
	doc.insert()
	if submit:
		doc.submit()
	return doc
