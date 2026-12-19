"""Exercises the real OpenAI client code path against a local OpenAI-compatible server (no network, no key)."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

pytest.importorskip("openai")

from chaosagent.agent import run_agent  # noqa: E402
from chaosagent.llm import OpenAIClient  # noqa: E402


def completion(tool_name, args):
    return {
        "id": "x", "object": "chat.completion", "created": 0, "model": "fake",
        "choices": [{
            "index": 0, "finish_reason": "tool_calls",
            "message": {"role": "assistant", "content": None, "tool_calls": [
                {"id": "call_1", "type": "function", "function": {"name": tool_name, "arguments": json.dumps(args)}}]},
        }],
    }


@pytest.fixture
def server():
    seen = []

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append(body)
            step = sum(m["role"] == "tool" for m in body["messages"])
            out = completion("run_sql", {"query": "SELECT count(*) FROM customers"}) if step == 0 else completion(
                "submit_answer", {"value": 400, "explanation": "count of customers"})
            data = json.dumps(out).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv, seen
    srv.shutdown()


def test_agent_loop_over_openai_compatible_api(server, healthy, monkeypatch):
    srv, seen = server
    monkeypatch.setenv("OPENAI_BASE_URL", f"http://127.0.0.1:{srv.server_port}/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    trace = run_agent(OpenAIClient("fake-model"), healthy, "How many customers are there?", "hardened")
    assert trace.final.kind == "answer" and trace.final.value == 400
    assert seen[0]["model"] == "fake-model" and seen[0]["temperature"] == 0.0
    assert {t["function"]["name"] for t in seen[0]["tools"]} >= {"run_sql", "get_freshness", "check_contract"}
    assert seen[1]["messages"][-1]["role"] == "tool"
