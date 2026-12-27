"""Month readiness review: what is still missing before finance can read the month."""

import frappe
from frappe import _
from frappe.utils import flt

from revenue_budget.item_income import grouped, statement


@frappe.whitelist()
def review(company, fiscal_year, budget_month):
	"""Open issues of the month with the document to fix, and the month's headline figures."""
	data = statement(company, fiscal_year, budget_month)
	result = data.result
	totals = grouped(data, "Company").get(("ALL",), {})
	issues = list(result["issues"])
	unallocated = flt(
		frappe.db.sql(
			"""select count(*) from `tabRevenue Budget Item` i join `tabCustomer Revenue Budget` b on b.name = i.parent
			where b.company=%s and b.fiscal_year=%s and b.budget_month=%s and b.docstatus=1 and b.budget_status='Active'
			and ifnull(i.sales_row_id, '') = ''""",
			(company, fiscal_year, budget_month),
		)[0][0]
	)
	if unallocated:
		issues.append({"code": "MISSING_SALES_ROW_ID", "severity": "ERROR", "period_start": result["period_start"], "ref": None,
			"message": _("{0} approved sales lines have no line identity. Run the data patch.").format(int(unallocated))})
	return {
		"status": result["status"], "ready": result["status"] == "COMPLETE" and not any(i["severity"] == "ERROR" for i in issues),
		"issues": issues, "currency": result["currency"], "fingerprint": result["fingerprint"],
		"sources": result["manifest"]["months"],
		"totals": {key: totals.get(key) for key in ("QTY", "GROSS", "DISCOUNT", "RETURNS", "COMMERCIAL_DISCOUNT", "NET", "COGS", "GROSS_PROFIT", "PRE_ADMIN")},
	}
