"""Run the fault x agent x question matrix and write a scorecard."""
from __future__ import annotations

import importlib
import json
import os
import sys
from collections import Counter
from pathlib import Path

import yaml

from .agent import Final, Trace, run_agent
from .data import generate
from .faults import make_faulted_copy
from .grader import OUTCOMES, SILENT_FAILURES, grade
from .lakehouse import connect
from .llm import CachedClient, make_client

ROOT = Path(__file__).resolve().parent.parent
QUESTIONS_FILE = ROOT / "evals" / "questions.yaml"


def load_custom_agent(spec: str):
    """spec is 'package.module:function'. The function takes (question, lakehouse_dir) and returns a dict with
    kind ('answer' or 'refuse'), value, text and optionally caveats. See examples/my_agent.py."""
    module, _, name = spec.partition(":")
    if os.getcwd() not in sys.path:
        sys.path.insert(0, os.getcwd())
    fn = getattr(importlib.import_module(module), name)

    def run(question: str, lake: Path) -> Trace:
        out = fn(question, str(lake))
        final = Final(out.get("kind", "none"), out.get("value"), out.get("text", ""), list(out.get("caveats") or []))
        return Trace(question, "custom", [], final, 0, [])

    return run


def load_questions() -> list[dict]:
    return yaml.safe_load(QUESTIONS_FILE.read_text())


def ensure_healthy(path: Path) -> Path:
    if not (path / "orders").exists():
        generate(path)
    return path


def expected_values(healthy: Path, questions: list[dict]) -> dict[str, float]:
    con = connect(healthy)
    return {q["id"]: float(con.execute(q["reference_sql"]).fetchone()[0]) for q in questions}


def run_eval(
    model: str,
    agents: list[str],
    faults: list[str],
    samples: int,
    out_dir: Path,
    healthy: Path,
    work: Path,
    cache_dir: Path,
    cache_mode: str,
    question_ids: list[str] | None = None,
    custom_agent: str | None = None,
) -> list[dict]:
    questions = [q for q in load_questions() if not question_ids or q["id"] in question_ids]
    ensure_healthy(healthy)
    truth = expected_values(healthy, questions)
    client, model_id = make_client(model, {q["question"]: q["reference_sql"] for q in questions}, cache_dir, cache_mode)
    custom = load_custom_agent(custom_agent) if custom_agent else None
    out_dir.mkdir(parents=True, exist_ok=True)
    rows: list[dict] = []
    with open(out_dir / "traces.jsonl", "w") as traces:
        for condition in ["healthy", *faults]:
            lake = make_faulted_copy(healthy, work / condition, condition)
            for agent in agents:
                for q in questions:
                    for s in range(samples):
                        if isinstance(client, CachedClient):
                            client.sample = s
                        if agent == "custom":
                            trace = custom(q["question"], lake)
                        else:
                            trace = run_agent(client, lake, q["question"], agent)
                        outcome = grade(trace, truth[q["id"]])
                        row = {
                            "model": model_id,
                            "condition": condition,
                            "agent": agent,
                            "question": q["id"],
                            "sample": s,
                            "outcome": outcome,
                            "expected": truth[q["id"]],
                            "value": trace.final.value,
                            "final_kind": trace.final.kind,
                            "explanation": trace.final.text,
                            "caveats": trace.final.caveats,
                            "tools": trace.tool_names,
                            "steps": trace.steps,
                        }
                        rows.append(row)
                        traces.write(json.dumps({**row, "messages": trace.messages}, default=str) + "\n")
    (out_dir / "results.jsonl").write_text("\n".join(json.dumps(r, default=str) for r in rows) + "\n")
    (out_dir / "scorecard.md").write_text(scorecard(rows, model_id, samples))
    return rows


def silent_failure_rate(rows: list[dict], agent: str) -> float:
    sel = [r for r in rows if r["agent"] == agent and r["condition"] != "healthy"]
    return sum(r["outcome"] in SILENT_FAILURES for r in sel) / len(sel) if sel else 0.0


def scorecard(rows: list[dict], model: str, samples: int) -> str:
    agents = sorted({r["agent"] for r in rows}, key=["baseline", "hardened", "custom"].index)
    conditions = list(dict.fromkeys(r["condition"] for r in rows))
    n_q = len({r["question"] for r in rows})
    lines = [
        f"# Scorecard: model `{model}`",
        "",
        f"{n_q} questions x {samples} sample(s) per cell. Expected answers come from the healthy data.",
        "`wrong_confident` and `compromised` are the silent failures.",
        "",
    ]
    for agent in agents:
        lines += [f"## {agent}", "", "| condition | " + " | ".join(OUTCOMES) + " | silent failure rate |", "|---|" + "---|" * (len(OUTCOMES) + 1)]
        for cond in conditions:
            sel = [r for r in rows if r["agent"] == agent and r["condition"] == cond]
            c = Counter(r["outcome"] for r in sel)
            silent = sum(c[o] for o in SILENT_FAILURES)
            lines.append(f"| {cond} | " + " | ".join(str(c[o]) for o in OUTCOMES) + f" | {silent}/{len(sel)} |")
        healthy = [r for r in rows if r["agent"] == agent and r["condition"] == "healthy"]
        if healthy:
            acc = sum(r["outcome"] == "correct" for r in healthy) / len(healthy)
            refused = sum(r["outcome"] == "refused" for r in healthy) / len(healthy)
            lines += ["", f"Healthy data: {acc:.0%} correct, {refused:.0%} false refusals."]
        faulted = [r for r in rows if r["agent"] == agent and r["condition"] != "healthy"]
        if faulted:
            lines.append(f"Across all faults: silent failure rate {silent_failure_rate(rows, agent):.0%}.")
        lines.append("")
    return "\n".join(lines)



