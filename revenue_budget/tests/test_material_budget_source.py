"""Exercise the report's aggregate on a private SQLite database without a Frappe site."""

import sqlite3
import unittest
from unittest.mock import Mock, call, patch

import frappe

from revenue_budget.revenue_budget.report.revenue_budget_material_requirements import budget


class TestMaterialBudgetSource(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE budgets (
                name TEXT, budget_month TEXT, customer_category TEXT, fiscal_year TEXT,
                company TEXT, docstatus INTEGER, budget_status TEXT, visible INTEGER
            );
            CREATE TABLE `tabRevenue Budget Item` (
                parent TEXT, parenttype TEXT DEFAULT 'Customer Revenue Budget',
                parentfield TEXT DEFAULT 'items', item_code TEXT, item_group TEXT,
                uom TEXT, planned_qty REAL
            );
            CREATE TABLE `tabItem` (name TEXT, item_group TEXT, stock_uom TEXT);
            CREATE TABLE `tabUOM Conversion Detail` (
                parent TEXT, parenttype TEXT, parentfield TEXT, uom TEXT, conversion_factor REAL
            );
            INSERT INTO budgets VALUES
                ('A', 'January', 'Domestic', '2026', '100% Co', 1, 'Active', 1),
                ('B', 'January', 'Export',   '2026', '100% Co', 1, 'Active', 1),
                ('C', 'February','Domestic', '2026', '100% Co', 1, 'Active', 1),
                ('draft',     'January', 'Domestic', '2026', '100% Co', 0, 'Active', 1),
                ('old',       'January', 'Domestic', '2026', '100% Co', 1, 'Superseded', 1),
                ('cancelled', 'January', 'Domestic', '2026', '100% Co', 1, 'Cancelled', 1),
                ('other-co',  'January', 'Domestic', '2026', 'Other',   1, 'Active', 1),
                ('last-year', 'January', 'Domestic', '2025', '100% Co', 1, 'Active', 1),
                ('hidden',    'January', 'Domestic', '2026', '100% Co', 1, 'Active', 0);
            INSERT INTO `tabItem` VALUES ('Tea', 'Tea Products', 'Kg'), ('Soap', 'Soaps', 'Each');
            INSERT INTO `tabUOM Conversion Detail` VALUES ('Tea', 'Item', 'uoms', 'Box', 10);
            INSERT INTO `tabRevenue Budget Item` (parent, item_code, item_group, uom, planned_qty) VALUES
                ('A', 'Tea',  'Tea Products',  'Kg', 6),
                ('A', 'Soap', 'Soaps',         'Each', 1),
                ('B', 'Tea',  'Tea (Legacy)', 'Box', 2),
                ('C', 'Tea',  '',               '', 1);
            INSERT INTO `tabRevenue Budget Item` (parent, item_code, uom, planned_qty)
                SELECT name, 'Tea', 'Kg', 500 FROM budgets WHERE name NOT IN ('A', 'B', 'C');
            INSERT INTO `tabRevenue Budget Item` VALUES
                ('A', 'Other Parent', 'items', 'Tea', 'Tea Products', 'Kg', 500),
                ('A', 'Customer Revenue Budget', 'elsewhere', 'Tea', 'Tea Products', 'Kg', 500);
        """)
        site = Mock()
        site.get_list.side_effect = self.permitted_parents
        site.db.sql.side_effect = self.run_aggregate
        def throw(message):
            raise ValueError(message)

        site.throw.side_effect = throw
        self.site = site
        for replacement in (
            patch.object(budget, "frappe", site),
            patch.object(budget, "_", lambda message: message),
            patch.object(budget, "get_descendants_of", return_value=["Tea Products", "Tea (Legacy)"]),
        ):
            replacement.start()
            self.addCleanup(replacement.stop)

    def permitted_parents(self, doctype, *, filters, fields, run, **kwargs):
        self.assertEqual(doctype, "Customer Revenue Budget")
        self.assertFalse(run)
        # Emulate the SELECT that get_list(run=False) returns for a restricted user.
        conditions = ["visible = 1"]
        for field, value in filters.items():
            literal = self.db.execute("SELECT quote(?)", (value,)).fetchone()[0]
            conditions.append(f"{field} = {literal}")
        return f"SELECT {', '.join(fields)} FROM budgets WHERE {' AND '.join(conditions)}"

    def run_aggregate(self, query, params, *, as_dict):
        self.assertTrue(as_dict)
        # Model PyMySQL percent interpolation while binding the values through SQLite.
        tokens = {}
        bindings = {}
        for field, value in params.items():
            if isinstance(value, tuple):
                members = {f"{field}_{i}": element for i, element in enumerate(value)}
                tokens[field] = "(" + ", ".join(":" + key for key in members) + ")"
                bindings.update(members)
            else:
                tokens[field] = ":" + field
                bindings[field] = value
        return [frappe._dict(row) for row in self.db.execute(query % tokens, bindings)]

    def quantities(self, **filters):
        rows = budget.get_budget_rows({"company": "100% Co", "fiscal_year": "2026", **filters})
        return {(row.finished_item, row.budget_month, row.customer_category, row.finished_item_group): row.qty
                for row in rows}

    def test_only_active_visible_monthly_demand_and_historical_uom(self):
        self.assertEqual(self.quantities(), {
            ("Tea", "January", None, None): 26,
            ("Tea", "February", None, None): 1,
            ("Soap", "January", None, None): 1,
        })
        self.site.has_permission.assert_has_calls([
            call("Customer Revenue Budget", "report", throw=True),
            call("Customer Revenue Budget", "read", throw=True),
            call("Company", "read", doc="100% Co", throw=True),
        ])

    def test_category_and_finished_item_filters(self):
        self.assertEqual(self.quantities(view="Customer Category", finished_item="Tea"), {
            ("Tea", "January", "Domestic", None): 6,
            ("Tea", "January", "Export", None): 20,
            ("Tea", "February", "Domestic", None): 1,
        })
        self.assertEqual(self.quantities(customer_category="Export"), {("Tea", "January", None, None): 20})

    def test_finished_group_descendants_and_legacy_group_fallback(self):
        self.assertEqual(self.quantities(view="Finished Item Group", finished_item_group="Beverages"), {
            ("Tea", "January", None, "Tea Products"): 6,
            ("Tea", "January", None, "Tea (Legacy)"): 20,
            ("Tea", "February", None, "Tea Products"): 1,
        })
        self.site.has_permission.assert_any_call("Item Group", "read", doc="Beverages", throw=True)

    def test_missing_or_inconsistent_uom_cannot_partially_price_a_month(self):
        for factors in ([], [0], [10, 20]):
            with self.subTest(factors=factors):
                self.db.execute("DELETE FROM `tabUOM Conversion Detail`")
                self.db.executemany(
                    "INSERT INTO `tabUOM Conversion Detail` VALUES ('Tea', 'Item', 'uoms', 'Box', ?)",
                    [(factor,) for factor in factors],
                )
                with self.assertRaisesRegex(ValueError, "stock UOM conversion for budget item Tea"):
                    self.quantities()
