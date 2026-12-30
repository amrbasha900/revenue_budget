"""Protect the approval boundary for a sale, a revision and a bulk revision."""

import frappe
from frappe import _
from frappe.utils import flt

# The only nested submissions are documents constructed in Python from a reviewed
# bulk update or change request. A JSON field or a boolean flag cannot grant this marker.
_GENERATED = object()

BUDGET = "Customer Revenue Budget"
BUDGET_FIELDS = (
	"company", "customer", "customer_category", "fiscal_year", "budget_month",
	"currency", "exchange_rate", "is_export", "customer_group", "territory", "supersedes",
)
ITEM_FIELDS = (
	"item_code", "sales_row_id", "planned_qty", "planned_rate", "discount_mode",
	"discount_unit_amount", "planned_discount_percentage", "planned_return_quantity",
	"commercial_discount_amount", "item_group", "brand", "product_cost_center", "income_account", "uom",
)
REQUEST_FIELDS = ("budget", "change_type", "reason", "new_exchange_rate", "bulk_update")
CHANGE_FIELDS = (
	"item_code", "new_item_code", "new_qty", "new_rate", "new_discount_percentage",
	"new_discount_unit_amount", "new_return_quantity",
)


def require_reviewer(saved):
	"""Use the locked, persisted document. Frappe has already set modified_by on the incoming one."""
	if not saved or not saved.owner or not saved.modified_by:
		frappe.throw(_("Save the draft and ask another user to approve it before proceeding."))
	if frappe.session.user in (saved.owner, saved.modified_by):
		frappe.throw(
			_("The creator and the last editor cannot approve their own sales plan or changes. Ask another user to approve."),
			frappe.PermissionError,
		)


def _values(doc, fields):
	values = []
	for name in fields:
		# Unit discounts derive this display percentage. A repeating fraction may
		# round on a database round trip. Compare the unit amount itself.
		if name == "planned_discount_percentage" and doc.get("discount_mode") == "Unit Amount":
			continue
		value = doc.get(name)
		df = doc.meta.get_field(name)
		if df and df.fieldtype in ("Check", "Float", "Percent", "Currency", "Int"):
			value = flt(value)
		values.append(value if value != "" else None)
	return values


def _inputs(doc):
	if doc.doctype == BUDGET:
		return _values(doc, BUDGET_FIELDS), [_values(row, ITEM_FIELDS) for row in doc.items]
	return _values(doc, REQUEST_FIELDS), [_values(row, CHANGE_FIELDS) for row in doc.details]


def check_submission(doc):
	if doc.flags.get("_reviewed_sale") is _GENERATED:
		return
	saved = doc.get_doc_before_save()
	require_reviewer(saved)
	if doc.flags.get("revision_application") or _inputs(saved) != _inputs(doc):
		frappe.throw(_("The sales inputs changed. Save the draft and ask another user to review it again."))


def submit_generated(doc):
	"""Only for a new server-built document inside the reviewed parent transaction."""
	if not doc.is_new():
		frappe.throw(_("Expected a new document generated from the approved change."))
	doc.flags._reviewed_sale = _GENERATED
	try:
		doc.insert()
		doc.submit()
	finally:
		doc.flags.pop("_reviewed_sale", None)
