import frappe

from revenue_budget.maintenance import backfill_budgets


def execute():
	"""Fill the new budget fields on budgets entered before they existed."""
	for doctype in ("Revenue Budget Series", "Customer Revenue Budget", "Revenue Budget Item"):
		frappe.reload_doc("revenue_budget", "doctype", frappe.scrub(doctype))
	report = backfill_budgets()
	if report.skipped or report.conflicts:
		frappe.log_error(
			title="Revenue Budget backfill needs review",
			message=frappe.as_json({"skipped": report.skipped, "conflicts": report.conflicts}),
		)
