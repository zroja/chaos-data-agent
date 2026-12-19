"""A tiny Parquet lakehouse: customers, orders (hive-partitioned by month), reviews, plus pipeline metadata."""
from __future__ import annotations

import shutil
from pathlib import Path

import duckdb

TABLES = ("customers", "orders", "reviews")
SQL_ALLOWED_PREFIXES = ("select", "with", "describe", "show", "summarize")


def table_glob(root: Path, table: str) -> str:
    if table == "orders":
        return str(root / "orders" / "*" / "*.parquet")
    return str(root / f"{table}.parquet")


def table_files(root: Path, table: str) -> list[Path]:
    if table == "orders":
        return sorted((root / "orders").glob("*/*.parquet"))
    return [root / f"{table}.parquet"]


def connect(root: Path, *, sandbox: bool = True) -> duckdb.DuckDBPyConnection:
    """In-memory DuckDB with one view per lakehouse table.

    With sandbox=True the connection can only read inside the lakehouse directory, so a
    generated query cannot touch the rest of the filesystem.
    """
    root = Path(root).resolve()
    con = duckdb.connect(":memory:")
    for table in TABLES:
        glob = table_glob(root, table)
        extra = ", hive_partitioning=true" if table == "orders" else ""
        con.execute(f"CREATE VIEW {table} AS SELECT * FROM read_parquet('{glob}'{extra})")
    if sandbox:
        con.execute(f"SET allowed_directories=['{root}']")
        con.execute("SET enable_external_access=false")
    return con


def connect_meta(root: Path) -> duckdb.DuckDBPyConnection:
    """Connection that can also read the pipeline metadata. Used by the freshness tool, not by run_sql."""
    con = duckdb.connect(":memory:")
    con.execute(f"CREATE VIEW pipeline_runs AS SELECT * FROM read_parquet('{Path(root).resolve() / '_meta' / 'pipeline_runs.parquet'}')")
    return con


def copy_lakehouse(src: Path, dst: Path) -> Path:
    dst = Path(dst)
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst)
    return dst


def write_orders(con: duckdb.DuckDBPyConnection, root: Path, select_sql: str) -> None:
    """Replace the orders table with the result of select_sql, partitioned by order_month."""
    out = Path(root) / "orders"
    con.execute(f"CREATE OR REPLACE TEMP TABLE _orders_new AS {select_sql}")
    shutil.rmtree(out, ignore_errors=True)
    con.execute(f"COPY _orders_new TO '{out}' (FORMAT parquet, PARTITION_BY (order_month), FILENAME_PATTERN 'data_{{i}}')")
    con.execute("DROP TABLE _orders_new")


def write_table(con: duckdb.DuckDBPyConnection, path: Path, select_sql: str) -> None:
    con.execute(f"COPY ({select_sql}) TO '{path}' (FORMAT parquet)")
