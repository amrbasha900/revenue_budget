"""Offline end-to-end calculations using two budgets that share a subassembly."""
import sqlite3
import unittest
from unittest.mock import Mock, patch

import frappe

from revenue_budget.revenue_budget.report.revenue_budget_material_requirements import (
    revenue_budget_material_requirements as report,
    sources,
)


def part(code, qty, cost, child=None):
    return dict(item_code=code, stock_qty=qty, base_cost=cost, bom_no=child)


class TestMaterialRequirements(unittest.TestCase):
    def setUp(self):
        self.items = {
            code: dict(item_name=code, item_group=group, stock_uom=unit) for code, group, unit in
            (("A", "Finished", "Box"), ("B", "Finished", "Box"), ("S", "Assembly", "Each"),
             ("X", "Ingredients", "Kg"), ("Y", "Packaging", "Each"), ("Z", "Finished", "Box"))
        }
        self.boms = {
            "A1": dict(item="A", quantity=10, components=[part("S", 5, 999, "S1"), part("X", 30, 60)]),
            "B1": dict(item="B", quantity=1, components=[part("S", 2, 999, "S1")]),
            "S1": dict(item="S", quantity=2, components=[part("X", 8, 40), part("Y", 2, 14)]),
        }
        self.rows = [
            frappe._dict(finished_item=code, customer_category=category, finished_item_group="Finished",
                         budget_month=month, qty=qty) for code, month, category, qty in
            (("A", "January", "Local", 10), ("B", "January", "Export", 4), ("A", "February", "Local", 2))
        ]
        site = Mock()
        site._dict = frappe._dict
        site.db.get_value.side_effect = lambda dt, *args: "2026-07-01" if dt == "Fiscal Year" else "EGP"
        def throw(message):
            raise ValueError(message)

        site.throw.side_effect = throw
        self.stock = Mock(return_value={"X": dict(qty=101, rate=3), "Y": dict(qty=8, rate=7)})
        for key, value in {
            "_": lambda msg: msg, "frappe": site, "load_stock": self.stock, "get_budget_rows": lambda f: self.rows,
            "item_groups_in": lambda g: [g],
            "load_bom_data": lambda *a, **k: (self.items, {"A": "A1", "B": "B1"}, self.boms),
        }.items():
            patcher = patch.object(report, key, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_report(self, **filters):
        return report.execute({"fiscal_year": "2026", "company": "Test", **filters})

    def test_tree_keeps_each_occurrence_and_prices_leaves(self):
        columns, rows, warning = self.run_report()
        self.assertIsNone(warning)
        self.assertEqual([r["label"] for r in rows], ["A", "S", "X", "Y", "X", "B", "S", "X", "Y"])
        self.assertEqual([r["indent"] for r in rows], [0, 1, 2, 2, 1, 0, 1, 2, 2])
        self.assertEqual([r["value_1"] for r in rows[:5]], [195, 135, 100, 35, 60])
        self.assertEqual(rows[0]["total_value"], 234)
        self.assertEqual([c["fieldname"] for c in columns][5:7], ["qty_7", "value_7"])
        self.stock.assert_not_called()

    def test_views_reconcile_shared_raws_and_mixed_units(self):
        for view in ("Raw Material", "Customer Category", "Finished Item Group", "Raw Material Group", "Finished Item"):
            with self.subTest(view=view):
                _, rows, _ = self.run_report(view=view)
                self.assertEqual(sum(r["value_1"] for r in rows if not r["indent"]), 411)
                self.assertEqual(sum(r["qty_1"] for r in rows if r["label"] == "X"), 82)
                if view == "Finished Item Group":
                    self.assertIsNone(rows[0].get("total_qty"))

    def test_warehouse_balance_and_weighted_rate_are_separate_from_demand(self):
        _, rows, warning = self.run_report(view="Raw Material", rate_source="Stock Valuation", show_stock=1)
        self.assertIsNone(warning)
        self.assertEqual((rows[0]["stock_qty"], rows[0]["qty_1"], rows[0]["value_1"]), (101, 82, 246))
        self.stock.return_value.pop("Y")
        _, rows, warning = self.run_report(rate_source="Stock Valuation")
        self.assertIn("Y", warning)
        self.assertIsNone(rows[0]["value_1"])
        self.assertEqual(rows[0]["value_3"], 0)
        self.assertNotIn("stock_qty", rows[0])

    def test_price_list_source_prices_materials_from_the_settings_list(self):
        asked = {}

        def rates(price_list, codes, on_date, currency):
            asked.update(price_list=price_list, codes=set(codes), on_date=on_date, currency=currency)
            return {"X": 4}

        with patch.object(report, "default_price_list", {"Test": "Budget 2027"}.get), patch.object(report, "price_list_rates", rates):
            columns, rows, warning = self.run_report(view="Raw Material", rate_source="Price List")
        self.assertEqual(asked, dict(price_list="Budget 2027", codes={"X", "Y"}, on_date="2026-07-01", currency="EGP"))
        by_item = {row["item_code"]: row for row in rows}
        self.assertEqual((by_item["X"]["qty_1"], by_item["X"]["valuation_rate"], by_item["X"]["value_1"]), (82, 4, 328))
        self.assertIsNone(by_item["Y"]["valuation_rate"])
        self.assertIn("Y", warning)
        self.assertEqual(next(c["label"] for c in columns if c["fieldname"] == "valuation_rate"), "Unit Price")
        self.stock.assert_not_called()
        with patch.object(report, "default_price_list", lambda company: None):
            with self.assertRaisesRegex(ValueError, "Material Price List"):
                self.run_report(rate_source="Price List")

    def test_raw_group_filter_prunes_tree_and_keeps_batch_scale(self):
        _, rows, _ = self.run_report(raw_material_group="Packaging")
        self.assertEqual([r["label"] for r in rows], ["A", "S", "Y", "B", "S", "Y"])
        self.assertEqual((rows[0]["qty_1"], rows[0]["value_1"]), (10, 35))

    def test_missing_default_and_broken_or_recursive_component(self):
        self.rows.append(frappe._dict(self.rows[0], finished_item="Z"))
        _, rows, warning = self.run_report()
        self.assertIn("Z", warning)
        self.assertNotIn("Z", [row["label"] for row in rows])
        for child in ("missing", "S1"):
            self.boms["S1"]["components"] = [part("S", 1, 10, child)]
            with self.assertRaisesRegex(ValueError, "Cannot expand BOM"):
                self.run_report()

    def test_quantity_only_with_bom_does_not_read_stock_or_expose_amounts(self):
        cols, rows, _ = self.run_report(display="Quantity", rate_source="BOM")
        self.assertTrue(all(c["fieldtype"] != "Currency" for c in cols))
        self.assertNotIn("total_value", rows[0])
        self.stock.assert_not_called()

    def test_unit_valuation_shows_the_applied_material_rate_in_every_view(self):
        self.stock.return_value.update({"A": dict(qty=4, rate=90), "S": dict(qty=1, rate=45)})
        self.stock.return_value["X"]["rate"] = 0.004125
        self.stock.return_value["Y"]["rate"] = 0
        for view in report.VIEWS:
            with self.subTest(view=view):
                columns, rows, _ = self.run_report(view=view, rate_source="Stock Valuation", show_stock=1)
                rate_column = next(c for c in columns if c["fieldname"] == "valuation_rate")
                self.assertEqual((rate_column["fieldtype"], rate_column["options"]), ("Currency", "currency"))
                for row in rows:
                    if row.get("item_code") in ("X", "Y"):
                        self.assertEqual(row["valuation_rate"], self.stock.return_value[row["item_code"]]["rate"])
                        self.assertAlmostEqual(row["value_1"], row["qty_1"] * row["valuation_rate"])
                    else:
                        self.assertNotIn("valuation_rate", row)
        self.stock.return_value.pop("Y")
        _, rows, _ = self.run_report(view="Raw Material", rate_source="Stock Valuation")
        self.assertIsNone(next(r["valuation_rate"] for r in rows if r["item_code"] == "Y"))
        columns, rows, _ = self.run_report(view="BOM Tree", rate_source="BOM", show_stock=1)
        self.assertNotIn("valuation_rate", [c["fieldname"] for c in columns])
        self.assertTrue(all("valuation_rate" not in r for r in rows))

    def test_current_stock_uses_visible_warehouse_bins_once(self):
        bins = [frappe._dict(item_code="X", qty=10, stock_value=42, min_rate=3, max_rate=6),
                frappe._dict(item_code="Y", qty=0, stock_value=0, min_rate=3, max_rate=7)]
        with patch.object(sources.frappe, "has_permission"), patch.object(sources.frappe, "get_list",
                side_effect=[["Store A"], bins]) as queries, patch.object(
                    sources, "_latest_ledger_rates", return_value={"Y": 7.5}) as ledger:
            stock = sources.load_stock("Test", {"X", "Y"})
        self.assertEqual(stock, {"X": {"qty": 10, "rate": 4.2}, "Y": {"qty": 0, "rate": 7.5}})
        self.assertIn(["Bin", "warehouse", "in", ["Store A"]], queries.call_args.kwargs["filters"])
        ledger.assert_called_once_with("Test", ["Store A"], ["Y"])

    def test_bulk_sources_follow_linked_revision_and_do_not_explode(self):
        calls = []

        def query(dt, fields, filters, **kwargs):
            calls.append((dt, fields, filters))
            keys = filters[-1][-1]
            if dt == "Item":
                return [frappe._dict(name=key, item_name=key, item_group="G", stock_uom="Nos",
                                     variant_of="Template" if key == "V" else None) for key in keys]
            self.assertFalse(any(condition[1] == "company" for condition in filters))
            self.assertIn(["BOM", "docstatus", "=", 1], filters)
            self.assertIn(["BOM Item", "parentfield", "=", "items"], filters)
            self.assertNotIn("items.base_amount", fields)
            if filters[-1][1] == "item":
                self.assertIn(["BOM", "is_active", "=", 1], filters)
                self.assertIn(["BOM", "is_default", "=", 1], filters)
                components = [("t", "Template", 2, "X", "not-used", 1),
                              ("t", "Template", 1, "S", "old-submitted", 0),
                              ("b", "B", 1, "S", "old-submitted", 0),
                              ("foreign-b", "B", 1, "X", None, 0)]
            else:
                self.assertEqual(keys, ["old-submitted"])
                components = [("old-submitted", "S", 1, "Y", None, 0)]
            return [frappe._dict(name=name, item=item, quantity=2, idx=idx, item_code=code, bom_no=child,
                                 do_not_explode=stop, stock_qty=2, company="Test" if name == "b" else "Other")
                    for name, item, idx, code, child, stop in components]

        with patch.object(sources.frappe, "has_permission"), patch.object(sources.frappe, "get_list", query), \
                patch.object(sources, "has_plan_cost_field", return_value=False):
            items, roots, boms = sources.load_bom_data("Test", {"V", "B"}, include_cost=False)
        self.assertEqual(roots, {"V": "t", "B": "b"})
        self.assertEqual(set(items), {"V", "B", "Template", "X", "S", "Y"})
        self.assertEqual([r["bom_no"] for r in boms["t"]["components"]], ["old-submitted", None])
        # Finished defaults, the linked revision, then a default lookup for the unlinked leaf Y.
        self.assertEqual([f[-1][1:] for dt, _, f in calls if dt == "BOM"],
                         [["item", "in", ["B", "Template", "V"]], ["name", "in", ["old-submitted"]],
                          ["item", "in", ["Y"]]])

    def load(self, components, finished):
        """Load real source rows: BOM name -> (item, [(component, linked BOM, do not explode)])."""
        def query(dt, fields, filters, **kwargs):
            field, _, keys = filters[-1][1:]
            if dt == "Item":
                return [frappe._dict(name=key, item_name=key, item_group="G", stock_uom="Nos", variant_of=None)
                        for key in keys]
            return [frappe._dict(name=name, item=item, quantity=1, company="Test", idx=idx, item_code=code,
                                 bom_no=child, do_not_explode=stop, stock_qty=2)
                    for name, (item, lines) in components.items()
                    if (item if field == "item" else name) in keys
                    for idx, (code, child, stop) in enumerate(lines)]

        with patch.object(sources.frappe, "has_permission"), patch.object(sources.frappe, "get_list", query), \
                patch.object(sources, "has_plan_cost_field", return_value=False):
            return sources.load_bom_data("Test", finished, include_cost=False)

    def test_unlinked_component_is_expanded_with_its_default_bom(self):
        _, roots, boms = self.load({
            "P1": ("P", [("SEMI", None, 0), ("STOP", None, 1)]),
            "SEMI1": ("SEMI", [("BULK", None, 0)]),
            "BULK1": ("BULK", [("RAW", None, 0)]),
            "STOP1": ("STOP", [("RAW", None, 0)]),
        }, {"P"})
        self.assertEqual(roots, {"P": "P1"})
        self.assertEqual({name: [line["bom_no"] for line in bom["components"]] for name, bom in boms.items()},
                         {"P1": ["SEMI1", None], "SEMI1": ["BULK1"], "BULK1": [None]})

    def test_default_bom_that_loops_back_keeps_the_component_as_raw(self):
        _, _, boms = self.load({
            "P1": ("P", [("BULK", None, 0)]), "BULK1": ("BULK", [("P", "P1", 0)]),
            "Q1": ("Q", [("BULK", None, 0)]),
        }, {"P", "Q"})
        self.assertEqual(set(boms), {"P1", "Q1"})
        for bom in boms.values():
            self.assertIsNone(bom["components"][0]["bom_no"])
            self.assertTrue(bom["components"][0]["loop"])

    def test_chosen_assembly_is_listed_under_its_finished_products(self):
        _, rows, _ = self.run_report(raw_material="S")
        self.assertEqual([(r["label"], r["indent"]) for r in rows], [("A", 0), ("S", 1), ("B", 0), ("S", 1)])
        self.assertEqual([(r["qty_1"], r["value_1"]) for r in rows], [(10, 135), (5, 135), (4, 216), (8, 216)])
        for view in report.VIEWS[1:]:
            with self.subTest(view=view):
                _, rows, _ = self.run_report(view=view, raw_material="S")
                self.assertEqual(sum(r["value_1"] for r in rows if not r["indent"]), 351)
                self.assertEqual(sum(r["qty_1"] for r in rows if r["label"] == "S"), 13)
        _, rows, _ = self.run_report(view="Finished Item", raw_material="S", rate_source="Stock Valuation")
        self.assertEqual([r["label"] for r in rows], ["A", "S", "B", "S"])
        self.assertEqual(self.stock.call_args.args[1], {"X", "Y"})
        # Five S consume 20 X at 3 and 5 Y at 7.
        self.assertEqual(rows[0]["value_1"], 95)
        self.assertNotIn("valuation_rate", rows[1])

    def test_shared_paths_are_merged_before_descending_in_summary(self):
        self.rows[:] = self.rows[:1]
        name = "A1"
        for depth in range(22):
            code = f"Sub-{depth}"
            child = f"BOM-{depth}"
            self.items[code] = self.items["S"]
            self.boms[name] = dict(item=self.boms[name]["item"], quantity=1,
                                   components=[part(code, 1, 1, child), part(code, 1, 1, child)])
            self.boms[child] = dict(item=code, quantity=1, components=[part("X", 1, 2)])
            name = child
        _, rows, _ = self.run_report(view="Raw Material")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["qty_1"], 10 * 2**22)

    def test_foreign_bom_amounts_use_the_budget_currency(self):
        def bom(owner, currency):
            return {"company": owner, "currency": currency, "components": [{"base_cost": 2, "amount": 10}]}

        boms = {
            "local": bom("Budget", "USD"),
            "same-base": bom("Other EGP", "USD"),
            "recorded-in-egp": bom("USD Co", "EGP"),
            "converted": bom("USD Co", "USD"),
            "also-converted": bom("USD Co", "USD"),
            "no-rate": bom("EUR Co", "EUR"),
        }
        def lookup(doctype, key, field, **kwargs):
            if doctype == "Company":
                return {"Other EGP": "EGP", "USD Co": "USD", "EUR Co": "EUR"}[key]
            self.assertEqual(key["to_currency"], "EGP")
            self.assertEqual(key["for_buying"], 1)
            self.assertEqual(key["date"], ["<=", "2026-12-12"])
            return 50 if key["from_currency"] == "USD" else None

        with patch.object(sources.frappe, "db", Mock()) as db, patch.object(sources, "nowdate", return_value="2026-12-12"):
            db.get_value.side_effect = lookup
            sources._convert_bom_costs(boms, "Budget", "EGP")
            self.assertEqual(db.get_value.call_count, 5)
        self.assertEqual([b["components"][0]["base_cost"] for b in boms.values()], [2, 2, 10, 100, 100, None])

    def test_monthly_share_uses_same_denominator_in_all_views(self):
        for view in report.VIEWS:
            with self.subTest(view=view):
                columns, rows, message = self.run_report(view=view, show_monthly_share="1")
                self.assertIsNone(message)
                self.assertEqual([c["fieldname"] for c in columns if c["fieldtype"] == "Percent"],
                                 [f"share_{i}" for i in (*range(7, 13), *range(1, 7))])
                for row in rows:
                    self.assertAlmostEqual(row["share_1"], 100 * row["value_1"] / 411)
                    self.assertAlmostEqual(row["share_2"], 100 * row["value_2"] / 39)
                    self.assertIsNone(row["share_3"])
                self.assertAlmostEqual(sum(row["share_1"] for row in rows if not row["indent"]), 100)
        columns, rows, _ = self.run_report()
        self.assertFalse(any(c["fieldtype"] == "Percent" for c in columns))
        self.assertNotIn("share_1", rows[0])

    def test_monthly_share_for_filtered_raw_and_finished_item(self):
        displayed = [row for row in self.rows if row.finished_item == "A"]
        with patch.object(report, "get_budget_rows", side_effect=[displayed, self.rows]) as query:
            columns, rows, _ = self.run_report(view="Raw Material", raw_material="Y", finished_item="A",
                                               display="Quantity", rate_source="Stock Valuation",
                                               show_monthly_share=True)
        self.assertEqual(query.call_args.args[0], {"company": "Test", "fiscal_year": "2026"})
        self.stock.assert_called_once_with("Test", {"X", "Y"}, include_rate=True)
        self.assertEqual([r["label"] for r in rows], ["Y"])
        self.assertEqual(rows[0]["qty_1"], 5)
        self.assertAlmostEqual(rows[0]["share_1"], 35 / 337 * 100)
        self.assertEqual([c["fieldname"] for c in columns if c["fieldtype"] == "Currency"], ["valuation_rate"])
        self.assertEqual(rows[0]["valuation_rate"], 7)
        self.assertNotIn("value_1", rows[0])

    def test_missing_cost_outside_filtered_material_keeps_percentage_unknown(self):
        self.stock.return_value.pop("X")
        _, rows, message = self.run_report(view="Raw Material", raw_material_group="Packaging",
                                           rate_source="Stock Valuation", show_monthly_share=1)
        self.assertEqual(rows[0]["value_1"], 91)
        self.assertIsNone(rows[0]["share_1"])
        self.assertIn("January", message)
        self.assertNotIn("March", message)

    def test_missing_bom_is_note_only_across_views_and_monthly_shares(self):
        self.rows.append(frappe._dict(self.rows[0], finished_item="Z", customer_category="Only missing"))
        for view in report.VIEWS:
            with self.subTest(view=view):
                _, rows, message = self.run_report(view=view, show_monthly_share=1)
                self.assertIn("Z", message)
                self.assertNotIn("Z", [row["label"] for row in rows])
                self.assertNotIn("Only missing", [row["label"] for row in rows])
                headers = [r for r in rows if r["indent"] == 0]
                self.assertAlmostEqual(sum(r["share_1"] for r in headers), 100)
                self.assertEqual(sum(r["value_1"] for r in headers), 411)
        _, rows, message = self.run_report(view="Raw Material", raw_material="Y", show_monthly_share=1)
        self.assertIn("Z", message)
        self.assertAlmostEqual(rows[0]["share_1"], 91 / 411 * 100)

    def test_latest_visible_positive_ledger_rate_is_selected_per_item(self):
        # Exercise the window query on movements from a permission-scoped Frappe SELECT.
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.row_factory = sqlite3.Row
        conn.execute("create table movements (item_code, valuation_rate, posting_datetime, creation, name)")
        conn.executemany("insert into movements values (?, ?, ?, ?, ?)", [
            ("X", 95, 1, 5, "older-posting"), ("X", 75, 2, 1, "older-creation"),
            ("X", 15, 2, 2, "latest"), ("Y", 8, 1, 2, "independent")])
        fields = ["item_code", "valuation_rate", "posting_datetime", "creation", "name"]
        def sql(statement, as_dict):
            return [frappe._dict(row) for row in conn.execute(statement)]
        with patch.object(sources.frappe, "has_permission", return_value=True), patch.object(
            sources, "get_permitted_fields", return_value=fields
        ), patch.object(sources, "now_datetime", return_value="2026-12-12 12:00"), patch.object(
            sources.frappe, "get_list", return_value="select * from movements"
        ) as query, patch.object(sources.frappe, "db", Mock(sql=sql)):
            rates = sources._latest_ledger_rates("Test", ["Store A"], ["X", "Y"])
            self.assertEqual(rates, {"X": 15, "Y": 8})
            self.assertEqual(query.call_args.kwargs["filters"], {
                "company": "Test", "warehouse": ["in", ["Store A"]], "is_cancelled": 0, "docstatus": ["<", 2],
                "valuation_rate": [">", 0], "posting_datetime": ["<=", "2026-12-12 12:00"], "item_code": ["in", ["X", "Y"]]
            })
        with patch.object(sources.frappe, "has_permission", return_value=False), patch.object(
            sources.frappe, "get_list"
        ) as query:
            self.assertEqual(sources._latest_ledger_rates("Test", ["Store A"], ["X"]), {})
            query.assert_not_called()
