import frappe
from frappe import _
from frappe.model.document import Document


class RevenueBudgetSettings(Document):
	def validate(self):
		meta = frappe.get_meta("Item")
		for key in ("item_content_field", "content_description_field"):
			if self.get(key) and not meta.has_field(self.get(key)):
				frappe.throw(_("{0}: Item has no field named {1}.").format(_(self.meta.get_label(key)), frappe.bold(self.get(key))))
