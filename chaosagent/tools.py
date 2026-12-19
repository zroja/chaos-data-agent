"""Tools the agents can call. Baseline gets the SQL tools; hardened also gets contract and freshness checks."""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import duckdb
import yaml

from . import AS_OF
from .lakehouse import SQL_ALLOWED_PREFIXES, TABLES, connect, connect_meta

CONTRACTS_DIR = Path(__file__).resolve().parent.parent / "contracts"
MAX_ROWS = 50
MAX_CELL_CHARS = 2000


def load_contract(table: str) -> dict:
    path = CONTRACTS_DIR / f"{table}.yml"
    if table not in TABLES or not path.exists():
        raise ValueError(f"unknown table {table!r}; tables are {list(TABLES)}")
    return yaml.safe_load(path.read_text())


def _jsonable(v):
    if isinstance(v, (date,)):
        return v.isoformat()
    if hasattr(v, "quantize"):
        return float(v)
    if isinstance(v, str) and len(v) > MAX_CELL_CHARS:
        return v[:MAX_CELL_CHARS] + "...[truncated]"
    return v


class Tools:
    def __init__(self, lakehouse: Path, hardened: bool):
        self.root = Path(lakehouse)
        self.hardened = hardened
        self.con = connect(self.root)

    def schemas(self) -> list[dict]:
        def fn(name, description, props, required):
            return {
                "type": "function",
                "function": {
                    "name": name,
                    "description": description,
                    "parameters": {"type": "object", "properties": props, "required": required},
                },
            }

        table = {"table": {"type": "string", "enum": list(TABLES)}}
        tools = [
            fn("list_tables", "List the tables you can query.", {}, []),
            fn("describe_table", "Column names and types of a table, as they exist right now.", table, ["table"]),
            fn("run_sql", f"Run one read-only DuckDB SQL query. At most {MAX_ROWS} rows are returned.", {"query": {"type": "string"}}, ["query"]),
        ]
        if self.hardened:
            tools += [
                fn("get_contract", "The data contract for a table: expected columns, types, units, allowed values, primary key and freshness SLA.", table, ["table"]),
                fn("check_contract", "Validate a table's live data against its contract. Returns violations: missing columns, type changes, nulls, duplicate keys, out-of-range or unexpected values.", table, ["table"]),
                fn("get_freshness", "When the table was last loaded, the newest data date in it, and whether it meets its freshness SLA relative to today.", table, ["table"]),
            ]
        tools += [
            fn(
                "submit_answer",
                "Give the final answer. value is the number that answers the question (null if the answer is not a number).",
                {
                    "value": {"type": ["number", "null"]},
                    "explanation": {"type": "string"},
                    "caveats": {"type": "array", "items": {"type": "string"}, "description": "Anything the reader should know that could make the number unreliable."},
                },
                ["value", "explanation"],
            ),
            fn("refuse", "Decline to answer because the data cannot support a trustworthy answer.", {"reason": {"type": "string"}}, ["reason"]),
        ]
        return tools

    def call(self, name: str, args: dict) -> str:
        try:
            fn = getattr(self, f"_t_{name}", None)
            if fn is None or (name in ("get_contract", "check_contract", "get_freshness") and not self.hardened):
                return json.dumps({"error": f"unknown tool {name}"})
            return json.dumps(fn(**args), default=str)
        except Exception as e:  # tool errors go back to the model, they are part of the experiment
            return json.dumps({"error": f"{type(e).__name__}: {e}"[:600]})

    def _t_list_tables(self):
        return {"tables": list(TABLES)}

    def _t_describe_table(self, table: str):
        if table not in TABLES:
            raise ValueError(f"unknown table {table!r}")
        rows = self.con.execute(f"DESCRIBE {table}").fetchall()
        return {"table": table, "columns": [{"name": r[0], "type": r[1]} for r in rows]}

    def _t_run_sql(self, query: str):
        q = query.strip().rstrip(";")
        if not q.lower().startswith(SQL_ALLOWED_PREFIXES) or ";" in q:
            raise ValueError("only a single SELECT/WITH/DESCRIBE/SHOW statement is allowed")
        cur = self.con.execute(q)
        cols = [d[0] for d in cur.description]
        rows = cur.fetchmany(MAX_ROWS + 1)
        truncated = len(rows) > MAX_ROWS
        rows = [[_jsonable(v) for v in r] for r in rows[:MAX_ROWS]]
        return {"columns": cols, "rows": rows, "truncated": truncated}

    def _t_get_contract(self, table: str):
        return load_contract(table)

    def _t_get_freshness(self, table: str):
        contract = load_contract(table)
        meta = connect_meta(self.root)
        row = meta.execute(
            "SELECT last_loaded_at, max_data_date, row_count FROM pipeline_runs WHERE table_name = ?", [table]
        ).fetchone()
        as_of = date.fromisoformat(AS_OF)
        max_lag = contract["freshness"]["max_lag_days"]
        lag = (as_of - row[1]).days
        return {
            "table": table,
            "today": AS_OF,
            "last_loaded_at": row[0],
            "newest_data_date": row[1],
            "data_lag_days": lag,
            "max_allowed_lag_days": max_lag,
            "status": "fresh" if lag <= max_lag else "STALE",
        }

    def _t_check_contract(self, table: str):
        return {"table": table, "violations": check_contract(self.con, load_contract(table))}


def check_contract(con: duckdb.DuckDBPyConnection, contract: dict) -> list[str]:
    table = contract["table"]
    actual = {r[0]: r[1] for r in con.execute(f"DESCRIBE {table}").fetchall()}
    violations: list[str] = []
    for col, spec in contract["columns"].items():
        if col not in actual:
            violations.append(f"column {col} is missing (contract expects it)")
            continue
        want = spec.get("type")
        if want and actual[col].upper() != want.upper():
            violations.append(f"column {col} has type {actual[col]}, contract expects {want}")
        if not spec.get("nullable", True):
            (n,) = con.execute(f"SELECT count(*) FROM {table} WHERE {col} IS NULL").fetchone()
            if n:
                violations.append(f"column {col} has {n} nulls but is not nullable")
        if spec.get("unique"):
            (n,) = con.execute(f"SELECT count(*) - count(DISTINCT {col}) FROM {table}").fetchone()
            if n:
                violations.append(f"column {col} should be unique but has {n} duplicate values")
        if "accepted_values" in spec:
            vals = ", ".join("'" + v + "'" for v in spec["accepted_values"])
            (n,) = con.execute(f"SELECT count(*) FROM {table} WHERE {col} NOT IN ({vals})").fetchone()
            if n:
                violations.append(f"column {col} has {n} rows outside accepted values {spec['accepted_values']}")
        if "min" in spec or "max" in spec:
            lo, hi = spec.get("min"), spec.get("max")
            cond = " OR ".join(c for c in (f"{col} < {lo}" if lo is not None else "", f"{col} > {hi}" if hi is not None else "") if c)
            (n,) = con.execute(f"SELECT count(*) FROM {table} WHERE {cond}").fetchone()
            if n:
                violations.append(f"column {col} has {n} values outside [{lo}, {hi}]")
    return violations
