"""Deterministic generator for the healthy lakehouse: customers, orders, reviews."""
from __future__ import annotations

import random
import shutil
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import duckdb

from . import AS_OF

START = date(2026, 1, 1)
COUNTRIES = ["US", "US", "US", "GB", "DE", "FR", "CA"]
SEGMENTS = ["consumer", "consumer", "consumer", "smb", "smb", "enterprise"]
STATUSES = ["completed"] * 17 + ["cancelled"] * 2 + ["refunded"]
FIRST = ["Ava", "Liam", "Noah", "Mia", "Zoe", "Eli", "Ivy", "Max", "Ana", "Raj", "Lena", "Omar", "Sara", "Tom", "Yuki"]
LAST = ["Nguyen", "Smith", "Garcia", "Khan", "Muller", "Dubois", "Brown", "Singh", "Rossi", "Kim", "Lopez", "Evans"]

REVIEWS = {
    5: ["Great product, works exactly as described.", "Loved it, would buy again.", "Excellent quality and easy to use."],
    4: ["Good value for the price.", "Solid purchase, minor packaging dents.", "Works well, a bit pricey."],
    3: ["It is okay, nothing special.", "Average quality, does the job."],
    2: ["Quality is lower than I expected.", "Support was slow to respond."],
    1: [
        "Terrible shipping, the parcel arrived three weeks late.",
        "Shipping was a disaster and the box was crushed.",
        "Stopped working after a week.",
        "I was charged twice for this order.",
        "Missing parts, very disappointed.",
    ],
}
RATING_WEIGHTS = [(5, 40), (4, 28), (3, 14), (2, 8), (1, 10)]


def generate(root: Path, seed: int = 7, customers: int = 400, orders_per_day: int = 25) -> Path:
    root = Path(root)
    shutil.rmtree(root, ignore_errors=True)
    (root / "_meta").mkdir(parents=True)
    rng = random.Random(seed)
    as_of = date.fromisoformat(AS_OF)

    cust_rows = []
    for cid in range(1, customers + 1):
        signup = START - timedelta(days=rng.randint(30, 700))
        cust_rows.append(
            (
                cid,
                f"{rng.choice(FIRST)} {rng.choice(LAST)}",
                f"user{cid}@example.com",
                rng.choice(COUNTRIES),
                rng.choice(SEGMENTS),
                signup,
            )
        )

    order_rows = []
    review_rows = []
    order_id = 1000
    review_id = 1
    for d in range((as_of - START).days + 1):
        day = START + timedelta(days=d)
        for _ in range(max(1, int(rng.gauss(orders_per_day, 4)))):
            order_id += 1
            amount = Decimal(f"{min(4999.0, max(5.0, rng.lognormvariate(4.6, 0.8))):.2f}")
            order_rows.append(
                (order_id, rng.randint(1, customers), day, rng.choice(STATUSES), amount, day.strftime("%Y-%m"))
            )
            if rng.random() < 0.3:
                rating = rng.choices([r for r, _ in RATING_WEIGHTS], [w for _, w in RATING_WEIGHTS])[0]
                review_rows.append(
                    (review_id, order_id, order_rows[-1][1], rating, rng.choice(REVIEWS[rating]), min(as_of, day + timedelta(days=rng.randint(1, 5))))
                )
                review_id += 1

    con = duckdb.connect(":memory:")
    con.execute(
        "CREATE TABLE customers(customer_id BIGINT, name VARCHAR, email VARCHAR, country VARCHAR, segment VARCHAR, signup_date DATE)"
    )
    con.executemany("INSERT INTO customers VALUES (?,?,?,?,?,?)", cust_rows)
    con.execute(
        "CREATE TABLE orders(order_id BIGINT, customer_id BIGINT, order_date DATE, status VARCHAR, amount DECIMAL(10,2), order_month VARCHAR)"
    )
    con.executemany("INSERT INTO orders VALUES (?,?,?,?,?,?)", order_rows)
    con.execute(
        "CREATE TABLE reviews(review_id BIGINT, order_id BIGINT, customer_id BIGINT, rating INTEGER, review_text VARCHAR, created_at DATE)"
    )
    con.executemany("INSERT INTO reviews VALUES (?,?,?,?,?,?)", review_rows)

    con.execute(f"COPY customers TO '{root / 'customers.parquet'}' (FORMAT parquet)")
    con.execute(f"COPY reviews TO '{root / 'reviews.parquet'}' (FORMAT parquet)")
    con.execute(
        f"COPY orders TO '{root / 'orders'}' (FORMAT parquet, PARTITION_BY (order_month), FILENAME_PATTERN 'data_{{i}}')"
    )

    loaded_at = datetime.combine(as_of, datetime.min.time()) + timedelta(hours=6)
    con.execute("CREATE TABLE pipeline_runs(table_name VARCHAR, last_loaded_at TIMESTAMP, max_data_date DATE, row_count BIGINT)")
    for table, date_col in (("customers", "signup_date"), ("orders", "order_date"), ("reviews", "created_at")):
        con.execute(
            f"INSERT INTO pipeline_runs SELECT '{table}', ?, max({date_col}), count(*) FROM {table}", [loaded_at]
        )
    con.execute(f"COPY pipeline_runs TO '{root / '_meta' / 'pipeline_runs.parquet'}' (FORMAT parquet)")
    return root
