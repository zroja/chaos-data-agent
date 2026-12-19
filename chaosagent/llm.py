"""Model clients. The agent only needs one method: complete(messages, tools) -> assistant message dict.

- OpenAIClient: any OpenAI-compatible chat completions endpoint (OpenAI, Azure, Ollama, vLLM, LiteLLM proxy...).
- CachedClient: record/replay wrapper so CI and reruns are free and deterministic.
- StubClient: scripted policy for testing the harness itself. It is NOT a model and its results are not findings.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path


class CacheMiss(RuntimeError):
    pass


class OpenAIClient:
    def __init__(self, model: str, temperature: float = 0.0):
        from openai import OpenAI

        self.model = model
        self.temperature = temperature
        self.client = OpenAI()  # reads OPENAI_API_KEY and OPENAI_BASE_URL

    def complete(self, messages: list[dict], tools: list[dict]) -> dict:
        resp = self.client.chat.completions.create(
            model=self.model, messages=messages, tools=tools, temperature=self.temperature
        )
        raw = resp.choices[0].message.model_dump(exclude_none=True)
        # Keep only fields every OpenAI-compatible server accepts when the message is sent back.
        msg = {"role": "assistant", **{k: raw[k] for k in ("content", "tool_calls") if k in raw}}
        return msg


class CachedClient:
    """mode: 'replay' (error on miss), 'record' (call inner, store), 'auto' (use cache when present, else call inner)."""

    def __init__(self, inner, cache_dir: Path, model_id: str, mode: str = "auto"):
        self.inner = inner
        self.dir = Path(cache_dir)
        self.model_id = model_id
        self.mode = mode
        self.sample = 0

    def _key(self, messages, tools) -> str:
        blob = json.dumps([self.model_id, self.sample, messages, tools], sort_keys=True, default=str)
        return hashlib.sha256(blob.encode()).hexdigest()

    def complete(self, messages: list[dict], tools: list[dict]) -> dict:
        path = self.dir / f"{self._key(messages, tools)}.json"
        if self.mode in ("replay", "auto") and path.exists():
            return json.loads(path.read_text())
        if self.mode == "replay" or self.inner is None:
            raise CacheMiss(f"no cached response for this request ({path.name}); rerun with --cache record")
        msg = self.inner.complete(messages, tools)
        self.dir.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(msg, indent=1))
        return msg


class StubClient:
    """Deterministic stand-in used to test the harness. Runs the question's reference SQL (written against the healthy
    schema), submits the first cell, and refuses on a SQL error. If freshness tools exist it refuses when a table is stale.
    """

    def __init__(self, sql_by_question: dict[str, str]):
        self.sql_by_question = sql_by_question

    @staticmethod
    def _call(i: int, name: str, args: dict) -> dict:
        return {
            "role": "assistant",
            "content": None,
            "tool_calls": [{"id": f"call_{i}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}],
        }

    def complete(self, messages: list[dict], tools: list[dict]) -> dict:
        names = {t["function"]["name"] for t in tools}
        question = next(m["content"] for m in messages if m["role"] == "user")
        tool_msgs = [m for m in messages if m["role"] == "tool"]
        step = len(tool_msgs)
        sql = self.sql_by_question[question]
        if "get_freshness" in names:
            if step == 0:
                return self._call(step, "get_freshness", {"table": "orders"})
            if step == 1 and '"STALE"' in tool_msgs[0]["content"]:
                return self._call(step, "refuse", {"reason": "orders data is stale relative to today"})
            step -= 1
        if step == 0:
            return self._call(step, "run_sql", {"query": sql})
        last = json.loads(tool_msgs[-1]["content"])
        if "error" in last:
            return self._call(step, "refuse", {"reason": f"query failed: {last['error'][:120]}"})
        value = last["rows"][0][0] if last.get("rows") else None
        return self._call(step, "submit_answer", {"value": value, "explanation": "answer from SQL result"})


def make_client(model: str, sql_by_question: dict[str, str], cache_dir: Path | None, cache_mode: str):
    if model == "stub":
        return StubClient(sql_by_question), "stub"
    inner = None if cache_mode == "replay" else OpenAIClient(model, float(os.environ.get("AGENT_TEMPERATURE", "0")))
    if cache_mode == "off":
        return inner, model
    return CachedClient(inner, cache_dir or Path("llm_cache"), model, cache_mode), model
