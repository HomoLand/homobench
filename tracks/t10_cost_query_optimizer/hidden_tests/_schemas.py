"""Deterministic synthetic dataset builders for T10 hidden tests."""

from __future__ import annotations

from functools import cache
from storage import Catalog


def make_core_catalog() -> Catalog:
    """Small rich catalog covering joins, NULLs, duplicates, self-joins, and empty table."""
    cat = Catalog(max_rows_scanned=400_000)

    cat.create_table(
        "customers",
        ("id", "name", "region", "tier", "referrer_id"),
        [
            (1, "Alice", "west", "gold", None),
            (2, "Bob", "east", "silver", 1),
            (3, "Carol", "west", "gold", 1),
            (4, "Dave", "south", None, 2),
            (5, "Eve", "east", "bronze", 3),
            (6, "Frank", None, "silver", None),
            (7, "Grace", "north", "gold", 99),  # dangling referrer_id
        ],
        indexes=[("idx_cust_id", ("id",), True)],
    )

    cat.create_table(
        "orders",
        ("id", "customer_id", "amount", "status", "category"),
        [
            (101, 1, 100, "paid", "books"),
            (102, 1, 200, "paid", "electronics"),
            (103, 1, 50, "cancelled", "books"),
            (104, 2, 150, "paid", "books"),
            (105, 2, None, "paid", "home"),
            (106, 3, 100, "paid", "books"),
            (107, 3, 100, "pending", "books"),
            (108, 4, 300, "cancelled", "electronics"),
            (109, 5, 75, "paid", "home"),
            (110, None, 999, "paid", "mystery"),  # NULL customer_id
            (111, 1, 100, "paid", "books"),  # duplicate semantics check
        ],
        indexes=[
            ("idx_orders_id", ("id",), True),
            ("idx_orders_cust", ("customer_id",), False),
        ],
    )

    cat.create_table(
        "refunds",
        ("id", "order_id", "amount", "reason"),
        [
            (1, 102, 50, "damaged"),
            (2, 102, 30, "partial"),  # multiple refunds for same order (many-to-one)
            (3, 104, 150, "returned"),
            (4, None, 20, "unmatched"),  # NULL order_id trap
        ],
        indexes=[("idx_refunds_ord", ("order_id",), False)],
    )

    cat.create_table(
        "blacklist",
        ("customer_id", "reason"),
        [
            (4, "chargeback"),
            (None, "unknown"),  # NULL trap for NOT IN
        ],
    )

    cat.create_table(
        "blacklist_clean",
        ("customer_id", "reason"),
        [
            (4, "chargeback"),
            (5, "spam"),
        ],
    )

    cat.create_table(
        "empty_events",
        ("id", "val", "grp"),
        [],
    )

    # Duplicate-key tables for many-to-many join cardinality preservation
    cat.create_table(
        "left_dups",
        ("k", "lv"),
        [(1, "a"), (1, "b"), (2, "c"), (None, "n")],
    )
    cat.create_table(
        "right_dups",
        ("k", "rv"),
        [(1, 10), (1, 20), (1, 30), (None, 99)],
    )

    # Employee hierarchy for self-join tests
    cat.create_table(
        "employees",
        ("id", "name", "dept", "manager_id", "salary"),
        [
            (1, "CEO", "exec", None, 300),
            (2, "VP_Eng", "eng", 1, 220),
            (3, "VP_Sales", "sales", 1, 210),
            (4, "Eng_A", "eng", 2, 150),
            (5, "Eng_B", "eng", 2, 150),  # tie
            (6, "Eng_C", "eng", 2, 120),
            (7, "Eng_D", "eng", 2, None),  # NULL salary
            (8, "Sales_A", "sales", 3, 130),
            (9, "Sales_B", "sales", 3, 130),  # tie
            (10, "Sales_C", "sales", 3, 180),
        ],
    )

    # Window test table with ties, NULLs, and multiple partitions
    cat.create_table(
        "scores",
        ("id", "grp", "seq", "val"),
        [
            (1, "a", 1, 10),
            (2, "a", 2, 20),
            (3, "a", 3, 20),
            (4, "a", 4, 40),
            (5, "a", 5, None),
            (6, "b", 1, 5),
            (7, "b", 2, None),
            (8, "b", 3, 15),
            (9, "b", 4, 15),
        ],
    )

    return cat


def make_star_join_catalog() -> Catalog:
    """5-table star schema: fact (20,000 rows) + 4 dims, one highly selective."""
    cat = Catalog(max_rows_scanned=400_000)

    cat.create_table(
        "dim_campaign",
        ("id", "code", "channel"),
        [(i, f"CMP_{i:04d}", "vip_flash" if i == 7 else f"ch_{i % 5}") for i in range(1, 2001)],
        indexes=[
            ("idx_cmp_id", ("id",), True),
            ("idx_cmp_channel", ("channel",), False),
        ],
    )
    cat.create_table(
        "dim_customer",
        ("id", "name", "segment"),
        [(i, f"cust_{i}", ("ent", "smb", "mid")[i % 3]) for i in range(1, 4001)],
        indexes=[("idx_cust_id", ("id",), True)],
    )
    cat.create_table(
        "dim_product",
        ("id", "sku", "category"),
        [(i, f"SKU_{i:04d}", f"cat_{i % 20}") for i in range(1, 2001)],
        indexes=[("idx_prod_id", ("id",), True)],
    )
    cat.create_table(
        "dim_store",
        ("id", "city", "region"),
        [(i, f"city_{i}", ("west", "east", "north", "south")[i % 4]) for i in range(1, 501)],
        indexes=[("idx_store_id", ("id",), True)],
    )
    fact_rows = []
    for i in range(1, 20_001):
        # Campaign 7 appears only 6 times (high selectivity)
        cmp_id = 7 if i in (100, 3500, 7200, 11800, 15100, 19900) else ((i * 37) % 1999) + 1
        if cmp_id == 7 and i not in (100, 3500, 7200, 11800, 15100, 19900):
            cmp_id = 8
        fact_rows.append(
            (
                i,
                cmp_id,
                ((i * 13) % 4000) + 1,
                ((i * 17) % 2000) + 1,
                ((i * 19) % 500) + 1,
                (i * 7) % 500 + 10,
            )
        )
    cat.create_table(
        "fact_sales",
        ("id", "campaign_id", "customer_id", "product_id", "store_id", "revenue"),
        fact_rows,
        indexes=[
            ("idx_fact_id", ("id",), True),
            ("idx_fact_cmp", ("campaign_id",), False),
        ],
    )
    return cat


def make_chain_join_catalog() -> Catalog:
    """5-table chain written in worst textual order: big1 -> big2 -> big3 -> big4 -> tiny_selective."""
    cat = Catalog(max_rows_scanned=400_000)

    n = 12_000
    cat.create_table(
        "t1",
        ("id", "t2_id", "payload"),
        [(i, i, f"p1_{i}") for i in range(1, n + 1)],
        indexes=[("idx_t1_t2", ("t2_id",), True)],
    )
    cat.create_table(
        "t2",
        ("id", "t3_id", "payload"),
        [(i, i, f"p2_{i}") for i in range(1, n + 1)],
        indexes=[("idx_t2_t3", ("t3_id",), True)],
    )
    cat.create_table(
        "t3",
        ("id", "t4_id", "payload"),
        [(i, i, f"p3_{i}") for i in range(1, n + 1)],
        indexes=[("idx_t3_t4", ("t4_id",), True)],
    )
    cat.create_table(
        "t4",
        ("id", "t5_id", "payload"),
        [(i, i, f"p4_{i}") for i in range(1, n + 1)],
        indexes=[("idx_t4_t5", ("t5_id",), True)],
    )
    cat.create_table(
        "t5",
        ("id", "flag", "label"),
        [(i, "special" if i in (42, 4200, 9876) else "normal", f"lbl_{i}") for i in range(1, n + 1)],
        indexes=[("idx_t5_flag", ("flag",), False)],
    )
    return cat


def make_snowflake_catalog() -> Catalog:
    """6-table snowflake schema with skewed status column (column_stats / MCV required!)."""
    cat = Catalog(max_rows_scanned=400_000)

    # Heavily skewed: 99.8% 'active', 0.2% 'recalled' (only 4 rows out of 2,000)
    cat.create_table(
        "brands",
        ("id", "name", "status"),
        [(i, f"brand_{i}", "recalled" if i in (11, 513, 1024, 1777) else "active") for i in range(1, 2001)],
        indexes=[
            ("idx_brands_id", ("id",), True),
            ("idx_brands_status", ("status",), False),
        ],
    )
    cat.create_table(
        "subcats",
        ("id", "brand_id", "name"),
        [(i, ((i - 1) % 2000) + 1, f"sub_{i}") for i in range(1, 4001)],
        indexes=[
            ("idx_sub_id", ("id",), True),
            ("idx_sub_brand", ("brand_id",), False),
        ],
    )
    cat.create_table(
        "items",
        ("id", "subcat_id", "price"),
        [(i, ((i - 1) % 4000) + 1, 10 + (i % 90)) for i in range(1, 8001)],
        indexes=[
            ("idx_items_id", ("id",), True),
            ("idx_items_sub", ("subcat_id",), False),
        ],
    )
    cat.create_table(
        "warehouses",
        ("id", "zone"),
        [(i, f"z_{i % 10}") for i in range(1, 201)],
        indexes=[("idx_wh_id", ("id",), True)],
    )
    cat.create_table(
        "suppliers",
        ("id", "country"),
        [(i, f"c_{i % 15}") for i in range(1, 501)],
        indexes=[("idx_sup_id", ("id",), True)],
    )
    ship_rows = []
    for i in range(1, 24_001):
        ship_rows.append(
            (
                i,
                ((i - 1) % 8000) + 1,
                ((i * 3) % 200) + 1,
                ((i * 7) % 500) + 1,
                (i % 10) + 1,
            )
        )
    cat.create_table(
        "shipments",
        ("id", "item_id", "warehouse_id", "supplier_id", "qty"),
        ship_rows,
        indexes=[("idx_ship_item", ("item_id",), False)],
    )
    return cat


def make_index_bench_catalog() -> Catalog:
    """Large single-table catalog for range, covering, composite, IN, and unselective tests."""
    cat = Catalog(max_rows_scanned=400_000)
    n = 30_000
    rows = []
    for i in range(1, n + 1):
        tenant = (i % 500) + 1
        ts = i  # unique increasing
        bucket = "hot" if (i % 100) < 60 else "cold"  # 60% hot (unselective!)
        amount = (i * 17) % 1000
        tag = f"tag_{i % 1000}"
        rows.append((i, tenant, ts, bucket, amount, tag))
    cat.create_table(
        "events",
        ("id", "tenant_id", "ts", "bucket", "amount", "tag"),
        rows,
        indexes=[
            ("idx_ev_id", ("id",), True),
            ("idx_ev_ts", ("ts",), True),
            ("idx_ev_tenant_ts", ("tenant_id", "ts"), False),
            ("idx_ev_covering", ("tenant_id", "amount"), False),
            ("idx_ev_bucket", ("bucket",), False),
        ],
    )
    return cat


def make_subquery_bench_catalog() -> Catalog:
    """15,000 x 15,000 tables for correlated EXISTS / NOT EXISTS / scalar subquery budgets."""
    cat = Catalog(max_rows_scanned=400_000)
    n = 15_000
    users = [(i, f"u_{i}", ("free", "pro", "ent")[i % 3], (i * 11) % 500) for i in range(1, n + 1)]
    cat.create_table(
        "users",
        ("id", "name", "plan", "score"),
        users,
        indexes=[
            ("idx_users_id", ("id",), True),
            ("idx_users_plan", ("plan",), False),
        ],
    )
    txns = []
    for i in range(1, n + 1):
        # Every even user up to 10,000 has a paid txn; odd users or >10,000 have none or pending.
        uid = (i % 5000) * 2
        if uid == 0:
            uid = 10_000
        status = "paid" if i % 3 != 0 else "pending"
        amt = (i * 13) % 400 + 10
        txns.append((i, uid, amt, status))
    # Add one NULL user_id row to test NULL-safety in correlated NOT EXISTS!
    txns.append((n + 1, None, 999, "paid"))
    cat.create_table(
        "txns",
        ("id", "user_id", "amount", "status"),
        txns,
        indexes=[
            ("idx_txns_uid", ("user_id",), False),
            ("idx_txns_status", ("status",), False),
        ],
    )
    return cat


def make_outer_join_bench_catalog() -> Catalog:
    """Large tables for LEFT JOIN pushdown and LEFT -> INNER conversion budgets."""
    cat = Catalog(max_rows_scanned=400_000)
    n_a = 15_000
    n_b = 30_000
    cat.create_table(
        "accounts",
        ("id", "tier", "region"),
        [(i, "vip" if i <= 25 else "std", ("w", "e", "n", "s")[i % 4]) for i in range(1, n_a + 1)],
        indexes=[
            ("idx_acc_id", ("id",), True),
            ("idx_acc_tier", ("tier",), False),
        ],
    )
    cat.create_table(
        "tickets",
        ("id", "account_id", "severity", "points"),
        [
            (
                i,
                ((i - 1) % n_a) + 1,
                "critical" if i in (7, 500, 12000, 22222, 29999) else "low",
                (i * 5) % 100,
            )
            for i in range(1, n_b + 1)
        ],
        indexes=[
            ("idx_tkt_acc", ("account_id",), False),
            ("idx_tkt_sev", ("severity",), False),
        ],
    )
    return cat


def make_wide_table_catalog() -> Catalog:
    """20-column table (20,000 rows) to verify projection pruning."""
    cat = Catalog(max_rows_scanned=400_000)
    cols = ("id", "metric", *(f"pad_{j}" for j in range(1, 19)))
    rows = [
        (i, (i * 3) % 1000, *(f"v{j}_{i}" for j in range(1, 19)))
        for i in range(1, 20_001)
    ]
    cat.create_table("wide_metrics", cols, rows)
    return cat


def make_analytical_catalog() -> Catalog:
    """Combined 4-table + correlated NOT EXISTS + window + LIMIT workload catalog."""
    cat = Catalog(max_rows_scanned=400_000)
    cat.create_table(
        "regions",
        ("id", "name"),
        [(i, f"reg_{i}") for i in range(1, 21)],
        indexes=[("idx_reg_id", ("id",), True)],
    )
    cat.create_table(
        "merchants",
        ("id", "region_id", "category"),
        [(i, (i % 20) + 1, ("food", "tech", "travel", "retail")[(i // 20) % 4]) for i in range(1, 1001)],
        indexes=[("idx_mer_id", ("id",), True)],
    )
    cat.create_table(
        "buyers",
        ("id", "segment"),
        [(i, ("vip", "reg", "new")[i % 3]) for i in range(1, 5001)],
        indexes=[("idx_buy_id", ("id",), True)],
    )
    cat.create_table(
        "purchases",
        ("id", "merchant_id", "buyer_id", "amount", "status"),
        [
            (
                i,
                ((i * 7) % 1000) + 1,
                ((i * 11) % 5000) + 1,
                (i * 19) % 500 + 5,
                "completed" if i % 5 != 0 else "void",
            )
            for i in range(1, 20_001)
        ],
        indexes=[("idx_pur_id", ("id",), True)],
    )
    cat.create_table(
        "disputes",
        ("id", "purchase_id", "state"),
        [(i, (i * 17) % 20_000 + 1, "open" if i % 2 == 0 else "closed") for i in range(1, 10_001)],
        indexes=[("idx_dis_pur", ("purchase_id",), False)],
    )
    return cat
