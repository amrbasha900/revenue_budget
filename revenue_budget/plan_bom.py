"""Which BOM a planned cost is built from.

The active submitted BOM ticked in `custom_is_default_for_plan_cost_bom` comes first, then the active
default BOM. Within that order the BOMs of the planned company come before those of other companies. A
component follows the same rule: its ticked BOM replaces the revision linked in the parent BOM, and with
no ticked BOM the linked revision stays. A component set not to be exploded is never opened.

The tick box is a custom field of the site. On a site without it only the default BOM is used.
"""

import frappe
from frappe import _
from frappe.utils import escape_html, flt

PLAN_COST_FIELD = "custom_is_default_for_plan_cost_bom"


def has_plan_cost_field():
	return bool(frappe.get_meta("BOM").has_field(PLAN_COST_FIELD))


def preferred(candidates, company):
	"""The candidates that win for the company. More than one left means the choice is ambiguous."""
	local = [bom for bom in candidates if bom["company"] == company] or list(candidates)
	return [bom for bom in local if bom.get(PLAN_COST_FIELD)] or local


def ticked_for_component(candidates, company, parent_company):
	"""Ticked BOMs that replace a linked revision, from the planned company or else from the parent BOM's."""
	ticked = [bom for bom in candidates if bom.get(PLAN_COST_FIELD)]
	for owner in (company, parent_company):
		if found := [bom for bom in ticked if bom["company"] == owner]:
			return found
	return []


def newest(candidates):
	"""One of several ticked BOMs: the default one, or else the last one created."""
	return max(candidates, key=lambda bom: (bool(bom.get("is_default")), str(bom.get("creation")), bom["name"]))


def warn_repeated(repeated):
	"""Tell the user which BOM was used for each item that has several ticked ones."""
	if repeated:
		used = ", ".join(f"{escape_html(item)} ({escape_html(bom)})" for item, bom in sorted(repeated.items()))
		frappe.msgprint(
			_("More than one BOM is ticked for plan cost. The default one, or else the newest, was used: {0}").format(used),
			indicator="orange",
		)


class LoopingBOM(Exception):
	pass


class PlanBOMs:
	"""The exploded materials of items for one company. Every BOM is read once."""

	def __init__(self, company):
		self.company = company
		self.enabled = has_plan_cost_field()
		self.repeated = {}
		self._candidates = {}
		self._headers = {}
		self._lines = {}
		self._materials = {}

	def materials(self, item_code):
		"""The materials of the item's plan cost BOM, or None when it has no ticked and no default BOM."""
		if item_code not in self._materials:
			self._materials[item_code] = self._load(item_code)
		return self._materials[item_code]

	def _load(self, item_code):
		bom = self._choose(item_code, preferred(self.candidates(item_code), self.company))
		if not bom or not flt(self.header(bom).quantity):
			return None
		try:
			rows, _changed = self._explode(bom, ())
		except LoopingBOM:
			frappe.throw(_("BOM {0} leads back to itself. Check the BOMs linked in its components.").format(bom))
		groups = dict(
			frappe.get_all(
				"Item", filters={"name": ["in", [row.item_code for row in rows] or [""]]}, fields=["name", "item_group"], as_list=True
			)
		)
		for row in rows:
			row.item_group = groups.get(row.item_code)
		return frappe._dict(bom=bom, quantity=flt(self.header(bom).quantity), rows=rows)

	def candidates(self, item_code):
		if item_code not in self._candidates:
			fields = ["name", "company", "quantity", "is_default", "creation"]
			chosen = {"is_default": 1}
			if self.enabled:
				fields.append(PLAN_COST_FIELD)
				chosen[PLAN_COST_FIELD] = 1
			rows = frappe.get_all(
				"BOM", filters={"item": item_code, "is_active": 1, "docstatus": 1}, or_filters=chosen, fields=fields
			)
			self._candidates[item_code] = rows
			self._headers.update({row.name: row for row in rows})
		return self._candidates[item_code]

	def header(self, name):
		if name not in self._headers:
			self._headers[name] = frappe.db.get_value("BOM", name, ["name", "company", "quantity"], as_dict=True)
		return self._headers[name]

	def _choose(self, item_code, options):
		if not options:
			return None
		chosen = newest(options)["name"]
		if len(options) > 1:
			self.repeated[item_code] = chosen
		return chosen

	def _explode(self, name, path):
		"""Materials of one batch, and whether a ticked component BOM made them differ from the saved explosion."""
		if name in path:
			raise LoopingBOM(name)
		if not self.enabled:
			return self._saved(name), False
		rows, changed = [], False
		for line in self._read(name, "BOM Item", ["item_code", "bom_no", "do_not_explode", "stock_qty", "base_amount as amount"]):
			linked = None if line.do_not_explode else line.bom_no or None
			ticked = None if line.do_not_explode else self._choose(
				line.item_code, ticked_for_component(self.candidates(line.item_code), self.company, self.header(name).company)
			)
			child = ticked or linked
			if child:
				try:
					parts, child_changed = self._explode(child, (*path, name))
				except LoopingBOM:
					if child == linked:
						raise
					# The ticked BOM is made from this product, as in repacking: keep the component as a material.
					child, changed = None, changed or bool(linked)
			if child:
				changed = changed or child_changed or child != linked
				factor = flt(line.stock_qty) / flt(self.header(child).quantity)
				rows += [
					frappe._dict(item_code=row.item_code, stock_qty=flt(row.stock_qty) * factor, amount=flt(row.amount) * factor)
					for row in parts
				]
			else:
				rows.append(frappe._dict(item_code=line.item_code, stock_qty=flt(line.stock_qty), amount=flt(line.amount)))
		return (rows, True) if changed else (self._saved(name), False)

	def _saved(self, name):
		return self._read(name, "BOM Explosion Item", ["item_code", "stock_qty", "amount"])

	def _read(self, name, table, fields):
		if (name, table) not in self._lines:
			self._lines[name, table] = frappe.get_all(table, filters={"parent": name, "parenttype": "BOM"}, fields=fields, order_by="idx")
		return self._lines[name, table]
