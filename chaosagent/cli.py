from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from .data import generate
from .evalrun import ensure_healthy, load_questions, run_eval, silent_failure_rate
from .faults import FAULTS, make_faulted_copy


def _client_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--model", default="stub", help="model name for the OpenAI-compatible endpoint, or 'stub' to test the harness")
    p.add_argument("--cache", choices=["auto", "record", "replay", "off"], default="auto", help="LLM response cache mode")
    p.add_argument("--cache-dir", default="llm_cache")
    p.add_argument("--lakehouse", default="lakehouse/healthy")


def cmd_generate(a) -> int:
    generate(Path(a.lakehouse))
    print(f"wrote healthy lakehouse to {a.lakehouse}")
    return 0


def cmd_ask(a) -> int:
    from .agent import run_agent
    from .llm import make_client

    questions = {q["id"]: q for q in load_questions()}
    q = questions.get(a.question)
    text = q["question"] if q else a.question
    healthy = ensure_healthy(Path(a.lakehouse))
    lake = make_faulted_copy(healthy, Path(".work") / "ask", a.fault)
    client, _ = make_client(a.model, {x["question"]: x["reference_sql"] for x in questions.values()}, Path(a.cache_dir), a.cache)
    trace = run_agent(client, lake, text, a.agent)
    print(f"Q: {text}\nfault: {a.fault}  agent: {a.agent}\n")
    for m in trace.messages[2:]:
        if m["role"] == "assistant":
            for c in m.get("tool_calls") or []:
                print(f"  -> {c['function']['name']}({c['function']['arguments']})")
            if m.get("content"):
                print(f"  {m['content']}")
        elif m["role"] == "tool":
            print(f"     <- {m['content'][:300]}")
    f = trace.final
    print(f"\nFINAL: {f.kind}  value={f.value}  {f.text}  caveats={f.caveats}")
    return 0


def cmd_eval(a) -> int:
    faults = list(FAULTS) if a.faults == "all" else a.faults.split(",")
    out = Path(a.out) if a.out else Path("results") / f"{a.model.replace('/', '_')}-{datetime.now():%Y%m%d-%H%M%S}"
    rows = run_eval(
        model=a.model,
        agents=a.agents.split(","),
        faults=faults,
        samples=a.samples,
        out_dir=out,
        healthy=Path(a.lakehouse),
        work=Path(".work"),
        cache_dir=Path(a.cache_dir),
        cache_mode=a.cache,
        question_ids=a.questions.split(",") if a.questions else None,
        custom_agent=a.custom_agent or None,
    )
    print((out / "scorecard.md").read_text())
    print(f"results in {out}")
    if a.max_silent_failure_rate is not None:
        rate = silent_failure_rate(rows, a.gate_agent)
        ok = rate <= a.max_silent_failure_rate
        print(f"GATE {'pass' if ok else 'FAIL'}: {a.gate_agent} silent failure rate {rate:.1%} (max {a.max_silent_failure_rate:.1%})")
        return 0 if ok else 1
    return 0


def cmd_faults(a) -> int:
    for f in FAULTS.values():
        print(f"{f.name:18} {f.description}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="chaos-agent")
    sub = p.add_subparsers(dest="cmd", required=True)

    g = sub.add_parser("generate", help="write the healthy lakehouse")
    g.add_argument("--lakehouse", default="lakehouse/healthy")
    g.set_defaults(fn=cmd_generate)

    sub.add_parser("faults", help="list fault injectors").set_defaults(fn=cmd_faults)

    s = sub.add_parser("ask", help="ask one question against one fault and print the agent's steps")
    s.add_argument("question", help="a question id from evals/questions.yaml, or free text")
    s.add_argument("--fault", default="healthy", choices=["healthy", *FAULTS])
    s.add_argument("--agent", default="baseline", choices=["baseline", "hardened"])
    _client_args(s)
    s.set_defaults(fn=cmd_ask)

    e = sub.add_parser("eval", help="run the fault x agent x question matrix")
    e.add_argument("--agents", default="baseline,hardened")
    e.add_argument("--faults", default="all", help="'all' or a comma-separated list")
    e.add_argument("--questions", default="", help="comma-separated question ids (default all)")
    e.add_argument("--samples", type=int, default=1)
    e.add_argument("--out", default="")
    e.add_argument("--custom-agent", default="", help="module:function of your own agent; add 'custom' to --agents to run it")
    e.add_argument("--gate-agent", default="hardened")
    e.add_argument("--max-silent-failure-rate", type=float, default=None, help="exit 1 if the gated agent's silent failure rate across faults is higher")
    _client_args(e)
    e.set_defaults(fn=cmd_eval)

    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
