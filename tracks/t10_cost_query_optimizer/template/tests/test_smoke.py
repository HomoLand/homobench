"""Public smoke tests for the SQL query optimizer and executor."""

from __future__ import annotations

import unittest

from src.engine import execute_query
from storage import Catalog


class TestSmoke(unittest.TestCase):
    def _build_catalog(self) -> Catalog:
        cat = Catalog()
        cat.create_table(
            "customers",
            ("id", "name", "region"),
            [
                (1, "Alice", "west"),
                (2, "Bob", "east"),
                (3, "Carol", "west"),
                (4, "Dave", "south"),
            ],
            indexes=[("idx_customers_id", ("id",), True)],
        )
        cat.create_table(
            "orders",
            ("id", "customer_id", "amount", "status"),
            [
                (10, 1, 100, "paid"),
                (11, 1, 50, "pending"),
                (12, 2, 200, "paid"),
                (13, 3, 75, "paid"),
                (14, 3, 125, "paid"),
            ],
            indexes=[("idx_orders_cust", ("customer_id",), False)],
        )
        return cat

    def test_select_where(self) -> None:
        cat = self._build_catalog()
        res = execute_query(
            cat,
            "SELECT id, name FROM customers WHERE region = 'west' ORDER BY id ASC",
        )
        self.assertEqual(res.columns, ("id", "name"))
        self.assertEqual(res.rows, ((1, "Alice"), (3, "Carol")))

    def test_inner_join(self) -> None:
        cat = self._build_catalog()
        res = execute_query(
            cat,
            """
            SELECT c.name, o.amount
            FROM customers c
            INNER JOIN orders o ON c.id = o.customer_id
            WHERE o.status = 'paid'
            ORDER BY o.amount DESC
            """,
        )
        self.assertEqual(res.columns, ("name", "amount"))
        self.assertEqual(
            res.rows,
            (("Bob", 200), ("Carol", 125), ("Alice", 100), ("Carol", 75)),
        )

    def test_group_by(self) -> None:
        cat = self._build_catalog()
        res = execute_query(
            cat,
            """
            SELECT c.region, COUNT(*) AS cnt, SUM(o.amount) AS total
            FROM customers c
            INNER JOIN orders o ON c.id = o.customer_id
            WHERE o.status = 'paid'
            GROUP BY c.region
            ORDER BY c.region ASC
            """,
        )
        self.assertEqual(res.columns, ("region", "cnt", "total"))
        self.assertEqual(
            res.rows,
            (("east", 1, 200), ("west", 3, 300)),
        )

    def test_order_by_limit(self) -> None:
        cat = self._build_catalog()
        res = execute_query(
            cat,
            "SELECT id, amount FROM orders ORDER BY amount DESC LIMIT 2",
        )
        self.assertEqual(res.columns, ("id", "amount"))
        self.assertEqual(res.rows, ((12, 200), (14, 125)))


if __name__ == "__main__":
    unittest.main()
