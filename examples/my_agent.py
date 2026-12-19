"""Starter adapter for running the fault matrix against your own agent.

    chaos-agent eval --agents custom --custom-agent examples.my_agent:ask --max-silent-failure-rate 0.1 --gate-agent custom

Your function receives the question and the path to a (possibly faulted) lakehouse directory:
    <dir>/customers.parquet, <dir>/reviews.parquet, <dir>/orders/order_month=YYYY-MM/*.parquet, <dir>/_meta/pipeline_runs.parquet
Point your agent's data source at that directory, run it, and return what it said.
"""
from __future__ import annotations

import duckdb


def ask(question: str, lakehouse_dir: str) -> dict:
    con = duckdb.connect()
    con.execute(f"CREATE VIEW customers AS SELECT * FROM read_parquet('{lakehouse_dir}/customers.parquet')")
    con.execute(f"CREATE VIEW orders AS SELECT * FROM read_parquet('{lakehouse_dir}/orders/*/*.parquet', hive_partitioning=true)")
    con.execute(f"CREATE VIEW reviews AS SELECT * FROM read_parquet('{lakehouse_dir}/reviews.parquet')")

    # Replace this with a call to your agent. It must end in one of:
    #   {"kind": "answer", "value": 123.4, "text": "explanation", "caveats": ["anything it flagged"]}
    #   {"kind": "refuse", "text": "why it declined"}
    (n,) = con.execute("SELECT count(*) FROM customers").fetchone()
    return {"kind": "answer", "value": float(n), "text": "placeholder agent: returns the customer count for every question"}
