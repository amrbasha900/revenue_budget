"""One place that decides which budgets a user may read.

Reports, dashboards and readers build their SQL on top of the parent budgets returned here, so
user permissions, sharing and role rules apply to every aggregate and every denominator.
"""

import frappe
from frappe import _
from frappe.model.db_query import DatabaseQuery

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


# Documents about customers whose customers are not a field of their own: Frappe filters a list, and the rows of a
# table through their document, by the links of the document alone.
CUSTOMER_TABLES = {
	"Item Cost Plan": (("Item Cost Plan Share", "customer"),),
	"Revenue Budget Bulk Update": (("Revenue Budget Bulk Customer", "customer"), ("Revenue Budget Bulk Update Result", "customer")),
}
CHANGE_REQUEST = "Revenue Budget Change Request"


def _permitted_customers(user):
	"""SQL of the customers the user is limited to, by name, group or territory. None without such a limit."""
	found = frappe.permissions.get_user_permissions(user)
	where = []
	for doctype, column in (("Customer", "name"), ("Customer Group", "customer_group"), ("Territory", "territory")):
		names = sorted({row.doc for row in found.get(doctype, []) if row.applicable_for in (None, "", BUDGET)})
		if names:
			where.append(f"`{column}` in ({', '.join(frappe.db.escape(name, percent=False) for name in names)})")
	return f"select `name` from `tabCustomer` where {' and '.join(where)}" if where else None


def query_conditions(user=None, doctype=None):
	"""Used by the hook permission_query_conditions, so lists, exports, rows and links follow the same rule."""
	user = user or frappe.session.user
	if user == "Administrator":
		return ""
	if doctype == CHANGE_REQUEST:
		if not frappe.has_permission(BUDGET, "read", user=user):
			return "1 = 0"
		own = DatabaseQuery(BUDGET, user=user).build_match_conditions()
		return f"`tab{doctype}`.`budget` in (select `name` from `tab{BUDGET}` where {own})" if own else ""
	customers = _permitted_customers(user)
	if not customers:
		return ""
	return " and ".join(
		f"not exists (select 1 from `tab{table}` t where t.`parent` = `tab{doctype}`.`name` "
		f"and ifnull(t.`{field}`, '') != '' and t.`{field}` not in ({customers}))"
		for table, field in CUSTOMER_TABLES[doctype]
	)


def has_permission(doc, user=None):
	"""False for a stored document its list leaves out. None lets Frappe decide."""
	condition = query_conditions(user, doc.doctype)
	if condition and frappe.db.sql(
		f"select `name` from `tab{doc.doctype}` where `name` = {frappe.db.escape(doc.name or '', percent=False)} and not ({condition})"
	):
		return False
