"""Scale direct BOM components in stock units. All calculations are local to one report request."""
from collections import defaultdict
from dataclasses import dataclass, field
from graphlib import CycleError, TopologicalSorter


MONTH_COUNT = 12
# Limit the number of wide rows sent to the interactive table.
MAX_ROWS = 10000


class InvalidBOM(ValueError):
    pass


class ReportTooLarge(ValueError):
    pass


def zeros():
    return [0.0] * MONTH_COUNT


def accumulate(target, quantities, factor=1.0):
    for i, quantity in enumerate(quantities):
        target[i] += quantity * factor


def amounts(quantities, rate):
    if rate is None:
        return [None if qty else 0.0 for qty in quantities]
    return [qty * rate for qty in quantities]


def add_values(target, values):
    for i, value in enumerate(values):
        if value is None:
            target[i] = None
        elif target[i] is not None:
            target[i] += value


def total(values):
    return sum(values) if None not in values else None


@dataclass
class Part:
    item: str
    factor: float
    child: str | None
    rate: float | None


@dataclass
class Recipe:
    parts: list
    unit_cost: float | None
    full_unit_cost: float | None


@dataclass
class Totals:
    qty: list = field(default_factory=zeros)
    value: list = field(default_factory=zeros)


def compile_recipes(boms, items, raw_material, raw_groups, stock, stock_cost, need_cost, full_cost=False):
    """Child-first order allows shared subassemblies to be costed and filtered once.

    An assembly chosen as the raw material ends its branch: it is reported as one requirement at its
    complete cost, under the finished items that use it, instead of being split into its own materials.
    """
    # Costs below the chosen assembly are outside the selection, so they need the unfiltered total.
    full_cost = full_cost or bool(raw_material)
    def matches_bom(code, name):
        return name in boms and boms[name]["item"] in (code, items[code].get("variant_of"))

    dependencies = {}
    for name, bom in boms.items():
        if not bom["quantity"] or bom["quantity"] <= 0 or not bom["components"]:
            raise InvalidBOM(name)
        children = set()
        for line in bom["components"]:
            code, child = line["item_code"], line["bom_no"]
            if code not in items or (child and not matches_bom(code, child)):
                raise InvalidBOM(name)
            if line["stock_qty"] is None or line["stock_qty"] <= 0:
                raise InvalidBOM(name)
            if child:
                children.add(child)
        dependencies[name] = children
    try:
        ordered = list(TopologicalSorter(dependencies).static_order())
    except CycleError as error:
        raise InvalidBOM(error.args[1][0]) from error

    recipes, unpriced = {}, set()
    for name in ordered:
        bom = boms[name]
        parts, cost, full_unit_cost = [], 0.0, 0.0
        for line in bom["components"]:
            code, child = line["item_code"], line["bom_no"]
            batch_qty = float(line["stock_qty"])
            factor = batch_qty / float(bom["quantity"])
            if child:
                selected = bool(recipes[child].parts)
                rate = recipes[child].unit_cost
                full_rate = recipes[child].full_unit_cost
                if raw_material == code:
                    selected = raw_groups is None or items[code]["item_group"] in raw_groups
                    child, rate = None, full_rate
                    if selected and need_cost and rate is None:
                        unpriced.add(code)
            else:
                selected = (not raw_material or raw_material == code) and (
                    raw_groups is None or items[code]["item_group"] in raw_groups
                )
                rate = None
                if stock_cost:
                    rate = stock.get(code, {}).get("rate")
                elif line["base_cost"] is not None:
                    rate = float(line["base_cost"]) / batch_qty
                rate = float(rate) if rate is not None else None
                full_rate = rate
                if selected and need_cost and rate is None:
                    unpriced.add(code)
            if full_cost:
                full_unit_cost = (full_unit_cost + factor * full_rate
                                  if full_unit_cost is not None and full_rate is not None else None)
            if selected:
                parts.append(Part(code, factor, child, rate))
                cost = cost + factor * rate if cost is not None and rate is not None else None
        recipes[name] = Recipe(parts, cost, full_unit_cost if full_cost else None)
    return recipes, unpriced


class MaterialRequirements:
    def __init__(self, filters, items, roots, recipes, stock, currency, unassigned, month_costs=None,
                 assembly=None, prices=None):
        self.prices = prices or {}  # Planned price per material when the cost source is the price list.
        self.filters = filters
        self.items = items
        self.roots = roots
        self.recipes = recipes
        self.stock = stock
        self.currency = currency
        self.unassigned = unassigned
        self.month_costs = month_costs
        self.assembly = assembly  # Costed from its BOM, so no single stock valuation rate applies.
        self.rows = []

    def append(self, label, parent, depth, code=None, qty=None, value=None, uom=None, *, is_material=False):
        if len(self.rows) >= MAX_ROWS:
            raise ReportTooLarge
        row_id = str(len(self.rows) + 1)
        row = dict(row_id=row_id, parent_id=parent, indent=depth, label=label, currency=self.currency)
        if code:
            item = self.items[code]
            row.update(item_code=code, item_name=item["item_name"], uom=item["stock_uom"])
            if is_material and code != self.assembly and self.filters.rate_source == "Stock Valuation":
                row["valuation_rate"] = self.stock.get(code, {}).get("rate")
            elif is_material and code != self.assembly and self.filters.rate_source == "Price List":
                row["valuation_rate"] = self.prices.get(code, {}).get("rate")
            if self.filters.show_stock:
                row["stock_qty"] = self.stock.get(code, {}).get("qty", 0.0)
        elif uom:
            row["uom"] = uom
        for prefix, values in (("qty", qty), ("value", value)):
            if (prefix == "qty" and self.filters.display == "Value") or (
                prefix == "value" and self.filters.display == "Quantity"
            ):
                continue
            if values is not None:
                row.update({f"{prefix}_{i}": v for i, v in enumerate(values, 1)})
                row[f"total_{prefix}"] = total(values)
        if self.month_costs is not None and value is not None:
            for month, (amount, month_cost) in enumerate(zip(value, self.month_costs), 1):
                row[f"share_{month}"] = 100 * amount / month_cost if month_cost and amount is not None else None
        self.rows.append(row)
        return row_id

    def tree(self, demand):
        for (_, code), qty in sorted(demand.items()):
            bom = self.roots[code]
            recipe = self.recipes[bom]
            if not recipe.parts:
                continue
            # Iterative depth-first output preserves BOM row order and every distinct path.
            stack = [(code, bom, qty, recipe.unit_cost, None, 0)]
            while stack:
                item, child, required, rate, parent, depth = stack.pop()
                row_id = self.append(item, parent, depth, item, required, amounts(required, rate),
                                     is_material=not child)
                if child:
                    for part in reversed(self.recipes[child].parts):
                        stack.append((part.item, part.child, amounts(required, part.factor),
                                      part.rate, row_id, depth + 1))
        return self.rows

    def grouped(self, demand):
        # Carry vectors down the BOM graph once per group, combining demand at shared nodes.
        pending = defaultdict(lambda: defaultdict(zeros))
        leaves = defaultdict(dict)
        leaf_count = 0
        finished = self.filters.view == "Finished Item"
        for (group, code), qty in demand.items():
            bom = self.roots[code]
            if self.recipes[bom].parts:
                accumulate(pending[bom][group], qty)
        for bom in reversed(self.recipes):
            for group, qty in pending.pop(bom, {}).items():
                for part in self.recipes[bom].parts:
                    if part.child:
                        accumulate(pending[part.child][group], qty, part.factor)
                        continue
                    key = self.items[part.item]["item_group"] if self.filters.view == "Raw Material Group" else group
                    material = leaves[key].get(part.item)
                    if material is None:
                        leaf_count += 1
                        if leaf_count > MAX_ROWS:
                            raise ReportTooLarge
                        material = leaves[key][part.item] = Totals()
                    required = amounts(qty, part.factor)
                    accumulate(material.qty, required)
                    add_values(material.value, amounts(required, part.rate))

        flat = self.filters.view == "Raw Material"
        for group, materials in sorted(leaves.items(), key=lambda entry: entry[0] or ""):
            parent = None
            if not flat:
                subtotal = zeros()
                for material in materials.values():
                    add_values(subtotal, material.value)
                if finished:
                    qty = demand[(group, group)]
                    parent = self.append(group, None, 0, group, qty, subtotal)
                else:
                    units = {self.items[item]["stock_uom"] for item in materials}
                    qty = None
                    uom = None
                    if len(units) == 1:
                        uom = units.pop()
                        qty = zeros()
                        for material in materials.values():
                            accumulate(qty, material.qty)
                    parent = self.append(group or self.unassigned, None, 0, qty=qty, value=subtotal, uom=uom)
            for code, material in sorted(materials.items()):
                self.append(code, parent, 0 if flat else 1, code, material.qty, material.value, is_material=True)
        return self.rows
