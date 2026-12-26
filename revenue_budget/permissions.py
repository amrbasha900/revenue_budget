"""One place that decides which budgets a user may read.

Reports, dashboards and readers build their SQL on top of the parent budgets returned here, so
user permissions, sharing and role rules apply to every aggregate and every denominator.
"""

import frappe
from frappe import _

BUDGET = "Customer Revenue Budget"
PLAN = "Revenue Commercial Plan"
ACTIVE = {"docstatus": 1, "budget_status": "Active"}


def permitted_budget_query(filters=None, fields=("name",)):
	"""SQL selecting the budgets the user may read, ready to embed as a derived table.

	It is the complete Frappe list query, so it includes user permissions and shared records.
	The caller passes its own values as named parameters; literal percent signs are escaped here.
	"""
	frappe.has_permission(BUDGET, "read", throw=True)
	query = frappe.get_list(
		BUDGET, filters=filters or {}, fields=list(fields), order_by=None, limit_page_length=0, run=False
	)
	return query.replace("%", "%%")


def permitted_names(doctype, filters=None):
	return frappe.get_list(doctype, filters=filters or {}, pluck="name", limit_page_length=0, order_by=None)


def is_partial_scope(doctype, filters=None):
	"""True when records matching the filters exist that this user is not allowed to read."""
	total = frappe.db.count(doctype, filters or {})
	return len(permitted_names(doctype, filters)) != total


def require_full_scope(doctype, filters=None, what=None):
	"""Stop instead of passing partial numbers when a complete scope is required."""
	if is_partial_scope(doctype, filters):
		frappe.throw(
			_("You are not permitted to read every {0} in this scope, so the result would be partial.").format(
				what or _(doctype)
			),
			frappe.PermissionError,
		)
