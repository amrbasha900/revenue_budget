import frappe

from revenue_budget.maintenance import fill_missing_line_defaults


def execute():
	"""Fill what the lines of draft and approved budgets miss from their items, the brand and its defaults included."""
	result = fill_missing_line_defaults(drafts_only=0)
	if result.revise_cost_plans:
		frappe.log_error(
			title="Item Cost Plans to revise after filling cost centers",
			message=frappe.as_json(result.revise_cost_plans),
		)
