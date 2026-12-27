import frappe
from frappe import _
from frappe.model.document import Document


class RevenueBudgetSettings(Document):
	def validate(self):
		seen = set()
		for row in self.companies:
			if row.company in seen:
				frappe.throw(_("Row {0}: company {1} is already in the table.").format(row.idx, frappe.bold(row.company)))
			seen.add(row.company)
			if row.material_price_list:
				source = frappe.db.get_value("Price List", row.material_price_list, ["enabled", "buying"], as_dict=True)
				if not source or not source.enabled or not source.buying:
					frappe.throw(
						_("Row {0}: {1} is not an enabled buying price list.").format(row.idx, frappe.bold(row.material_price_list))
					)
			if row.raw_material_item_group and row.raw_material_item_group == row.packing_item_group:
				frappe.throw(_("Row {0}: the raw materials group and the packing group must be different.").format(row.idx))
