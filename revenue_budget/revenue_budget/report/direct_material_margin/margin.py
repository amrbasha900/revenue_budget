"""Sales against direct material cost, rolled up from item and customer lines. No database access here.

An item is costed only when every material in its BOM has a rate. The sales of an item that is not costed
stay in the sales figures but never enter a margin, so a missing price cannot look like a high margin.
"""

from collections import defaultdict
from dataclasses import dataclass, field

MONTH_COUNT = 12
MAX_ROWS = 10000
MEASURES = ("qty", "content", "gross", "sales", "costed_sales", "cost")
# Levels of the tree for each view, from the outside in.
VIEWS = {
	"Item": ("item",),
	"Customer": ("customer",),
	"Customer > Item": ("customer", "item"),
	"Item > Customer": ("item", "customer"),
	"Item Group > Item": ("item_group", "item"),
	"Customer Category > Customer": ("customer_category", "customer"),
	"Customer Category > Item": ("customer_category", "item"),
}


class TooManyRows(ValueError):
	pass


def zeros():
	return [0.0] * MONTH_COUNT


def ratio(part, whole):
	"""Percentage, or None where there is nothing to divide by."""
	return 100 * part / whole if whole else None


@dataclass
class Figures:
	"""Monthly figures of any set of lines, with what is needed to know which of them may be shown."""

	months: dict = field(default_factory=lambda: {key: zeros() for key in MEASURES})
	uoms: set = field(default_factory=set)
	content_units: set = field(default_factory=set)
	unit_contents: set = field(default_factory=set)
	items: set = field(default_factory=set)
	uncosted: set = field(default_factory=set)

	def add(self, line, item):
		month = line["month"]
		values = {"qty": line["qty"], "gross": line["gross"], "sales": line["sales"]}
		if item.content is not None:
			values["content"] = line["qty"] * item.content
		if item.unit_cost is not None:
			values["costed_sales"] = line["sales"]
			values["cost"] = line["qty"] * item.unit_cost
		else:
			self.uncosted.add(item.code)
		for key, value in values.items():
			self.months[key][month] += value
		self.items.add(item.code)
		self.uoms.add(item.uom)
		self.content_units.add(item.content_unit if item.content is not None else None)
		self.unit_contents.add(item.content)

	def total(self, key):
		return sum(self.months[key])

	@property
	def uom(self):
		return next(iter(self.uoms)) if len(self.uoms) == 1 else None

	@property
	def content_unit(self):
		"""The one content unit of these lines. Filters and kilograms have no meaningful sum."""
		return next(iter(self.content_units)) if len(self.content_units) == 1 else None

	@property
	def content_per_unit(self):
		"""Content of one sold unit, such as 12 filters. Blank where the items of a group hold different contents."""
		if self.content_unit is None or not self.uom or len(self.unit_contents) != 1:
			return None
		return next(iter(self.unit_contents))

	@property
	def costed(self):
		"""True when at least part of the lines has a known material cost."""
		return bool(self.items - self.uncosted)

	def month_values(self, measure):
		months = self.months
		if measure == "qty":
			return months["qty"] if self.uom else [None] * MONTH_COUNT
		if measure == "content":
			return months["content"] if self.content_unit is not None else [None] * MONTH_COUNT
		if measure == "sales":
			return months["sales"]
		if not self.costed:
			return [None] * MONTH_COUNT
		if measure == "cost":
			return months["cost"]
		margins = [sales - cost for sales, cost in zip(months["costed_sales"], months["cost"], strict=True)]
		if measure == "margin":
			return margins
		return [ratio(margin, sales) for margin, sales in zip(margins, months["costed_sales"], strict=True)]

	def summary(self):
		"""Totals of the selected months. A figure that cannot be known is None, never zero."""
		sales, gross, qty = self.total("sales"), self.total("gross"), self.total("qty")
		result = dict(
			uom=self.uom, qty=qty if self.uom else None, gross_sales=gross, deductions=gross - sales, sales=sales,
			uncosted_sales=sales - self.total("costed_sales") if self.uncosted else 0.0,
			content_per_unit=self.content_per_unit, content=None, content_unit=None, cost=None, margin=None, margin_percent=None, cost_percent=None,
			unit_cost=None, sales_per_content=None, cost_per_content=None, margin_per_content=None,
		)
		complete = not self.uncosted
		if self.costed:
			costed_sales, cost = self.total("costed_sales"), self.total("cost")
			margin = costed_sales - cost
			result.update(cost=cost, margin=margin, margin_percent=ratio(margin, costed_sales), cost_percent=ratio(cost, costed_sales))
			if complete and self.uom and qty:
				result["unit_cost"] = cost / qty
		if self.content_unit is not None:
			content = self.total("content")
			result.update(content=content, content_unit=self.content_unit)
			if content:
				result["sales_per_content"] = sales / content
				if complete:
					result["cost_per_content"] = result["cost"] / content
					result["margin_per_content"] = result["margin"] / content
		return result


@dataclass
class FinishedItem:
	code: str
	name: str
	group: str
	uom: str
	content: float | None
	content_unit: str
	bom: str | None
	unit_cost: float | None


@dataclass
class Node:
	figures: Figures = field(default_factory=Figures)
	children: dict = field(default_factory=dict)


def build_tree(lines, items, levels):
	root = Node()
	for line in lines:
		item = items[line["item"]]
		node = root
		node.figures.add(line, item)
		for level in levels:
			node = node.children.setdefault(line[level] or "", Node())
			node.figures.add(line, item)
	return root


SORTS = {
	"Product Margin": "margin", "Product Margin %": "margin_percent", "Sales": "sales",
	"Direct Material Cost": "cost", "Total Content": "content",
}


def ordered(nodes, sort_by):
	"""Highest first; what cannot be measured goes last; equal values by code."""
	key = SORTS.get(sort_by)
	if not key:
		return sorted(nodes.items())

	def rank(entry):
		value = entry[1].figures.summary()[key]
		return (value is None, -(value or 0), entry[0])

	return sorted(nodes.items(), key=rank)


class Rows:
	"""Flatten the tree into report rows, opening the BOM of an item under its deepest level."""

	def __init__(self, items, recipes, materials, names, levels, measures, months, sort_by, show_bom, currency):
		self.items, self.recipes, self.materials, self.names = items, recipes, materials, names
		self.levels, self.measures, self.months, self.sort_by = levels, measures, months, sort_by
		self.show_bom = show_bom and "item" in levels
		self.currency = currency
		self.rows = []

	def append(self, parent, depth, **values):
		if len(self.rows) >= MAX_ROWS:
			raise TooManyRows
		row_id = str(len(self.rows) + 1)
		self.rows.append(dict(row_id=row_id, parent_id=parent, indent=depth, currency=self.currency, **values))
		return row_id

	def monthly(self, figures):
		return {
			f"{measure}_{month + 1}": values[month]
			for measure in self.measures
			for values in [figures.month_values(measure)]
			for month in self.months
		}

	def build(self, root, total_label):
		self.walk(root, None, 0, None)
		if self.rows:
			self.append(None, 0, label=total_label, row_type="total", **root.figures.summary(), **self.monthly(root.figures))
		return self.rows

	def walk(self, node, parent, depth, item):
		for code, child in ordered(node.children, self.sort_by):
			level = self.levels[depth]
			current = code if level == "item" else item
			row = self.append(
				parent, depth, label=code, row_type=level, name=self.names[level].get(code) or code,
				**child.figures.summary(), **self.monthly(child.figures),
			)
			if child.children:
				self.walk(child, row, depth + 1, current)
			elif self.show_bom and self.items[current].bom:
				self.open_bom(self.items[current], child.figures, row, depth + 1)

	def open_bom(self, item, figures, parent, depth):
		cost, sales = figures.total("cost"), figures.total("sales")
		stack = [(part, parent, depth, 1.0) for part in reversed(self.recipes[item.bom].parts)]
		while stack:
			part, above, level, factor = stack.pop()
			factor *= part.factor
			material = self.materials[part.item]
			quantities = [qty * factor for qty in figures.months["qty"]]
			values = [qty * part.rate if part.rate is not None else None for qty in quantities]
			value = sum(values) if part.rate is not None else None
			row = dict(
				label=part.item, name=material["item_name"], row_type="assembly" if part.child else "material",
				uom=material["stock_uom"], qty_per_unit=factor, qty=sum(quantities), material_rate=part.rate, cost=value,
				unit_cost=factor * part.rate if part.rate is not None else None,
			)
			if value is not None:
				row["cost_percent"] = ratio(value, sales)
				if item.unit_cost is not None:
					row["cost_share"] = ratio(value, cost)
			for key, monthly in (("qty", quantities), ("cost", values)):
				if key in self.measures:
					row.update({f"{key}_{month + 1}": monthly[month] for month in self.months})
			row_id = self.append(above, level, **row)
			if part.child:
				stack.extend((child, row_id, level + 1, factor) for child in reversed(self.recipes[part.child].parts))


def boms_using(recipes, codes):
	"""BOMs that hold any of the materials at any level. Recipes are ordered child first."""
	found = set()
	for name, recipe in recipes.items():
		if any(part.item in codes or part.child in found for part in recipe.parts):
			found.add(name)
	return found


def material_costs(items, quantities, recipes):
	"""Cost of each raw material across the costed items, so it adds up to the direct material cost."""
	pending, costs = defaultdict(float), defaultdict(float)
	for code, qty in quantities.items():
		if items[code].unit_cost is not None:
			pending[items[code].bom] += qty
	for name in reversed(list(recipes)):
		qty = pending.pop(name, 0.0)
		if not qty:
			continue
		for part in recipes[name].parts:
			if part.child:
				pending[part.child] += qty * part.factor
			else:
				costs[part.item] += qty * part.factor * part.rate
	return costs


def rankings(lines, items, recipes, limit=10):
	"""The best and worst items and customers, and the materials that carry most of the cost."""
	by_item = build_tree(lines, items, ("item",))
	by_customer = build_tree(lines, items, ("customer",))

	def table(root):
		return [dict(code=code, **node.figures.summary()) for code, node in root.children.items()]

	def top(rows, key, reverse=True):
		known = [row for row in rows if row[key] is not None]
		return sorted(known, key=lambda row: (-row[key] if reverse else row[key], row["code"]))[:limit]

	products, customers = table(by_item), table(by_customer)
	quantities = {code: node.figures.total("qty") for code, node in by_item.children.items()}
	costs = material_costs(items, quantities, recipes)
	total = sum(costs.values())
	return dict(
		top_margin=top(products, "margin"),
		top_percent=top(products, "margin_percent"),
		low_percent=top(products, "margin_percent", reverse=False),
		losses=[row for row in top([row for row in products if (row["margin"] or 0) < 0], "margin", reverse=False)],
		customers=top(customers, "margin"),
		materials=[
			dict(code=code, cost=cost, share=ratio(cost, total))
			for code, cost in sorted(costs.items(), key=lambda entry: (-entry[1], entry[0]))[:limit]
		],
		uncosted=sorted((row for row in products if row["cost"] is None), key=lambda row: (-row["sales"], row["code"]))[:limit],
	)
