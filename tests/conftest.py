"""A stand-in for Supabase, OpenAI, Claude and Slack, so the tests use the real client libraries."""

import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))


class Fake:
    """The documents table, and an OpenAI that works, has no credits, or refuses one text."""

    def __init__(self):
        self.rows = []
        self.openai = "ok"      # ok | no_credits
        self.supabase = "ok"    # ok | down
        self.embedding_calls = 0
        self.claude = []        # the answers Claude gives, in order
        self.prompts = []
        self.slack = []
        self.slack_down = False

    def handle(self, method, url, body):
        if url.path.endswith("/embeddings"):
            self.embedding_calls += 1
            if self.openai == "no_credits":
                return 429, {"error": {"message": "You have no credits remaining.", "type": "insufficient_quota",
                                       "param": None, "code": "credit_balance_exhausted"}}
            if "TOO LONG" in str(body["input"]):
                return 400, {"error": {"message": "maximum context length", "type": "invalid_request_error",
                                       "param": None, "code": "context_length_exceeded"}}
            return 200, {"object": "list", "model": body["model"], "usage": {"prompt_tokens": 1, "total_tokens": 1},
                         "data": [{"object": "embedding", "index": 0, "embedding": [0.5] * 1536}]}

        if url.path == "/v1/messages":
            self.prompts.append(body)
            content = self.claude.pop(0)
            tools = any(block["type"] == "tool_use" for block in content)
            return 200, {"id": "msg_1", "type": "message", "role": "assistant", "model": body["model"],
                         "content": content, "stop_reason": "tool_use" if tools else "end_turn",
                         "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}}
        if url.path.startswith("/v1/models/"):
            return 200, {"id": url.path.split("/")[-1], "type": "model", "display_name": "Claude",
                         "created_at": "2026-01-01T00:00:00Z"}
        if url.path == "/slack":
            if self.slack_down:
                return 404, "no_service"
            self.slack.append(body)
            return 200, "ok"

        assert url.path == "/rest/v1/documents", url.path
        if self.supabase == "down":
            return 500, {"message": "down", "code": "500", "details": None, "hint": None}
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        rows = [r for r in self.rows
                if (query.get("embedding") != "is.null" or r["embedding"] is None)
                and ("id" not in query or query["id"] == f"eq.{r['id']}")]
        if method == "GET":
            start = int(query.get("offset", 0))
            return 200, rows[start:start + int(query.get("limit", 1000))]
        if method == "POST":
            self.rows.append({"id": len(self.rows) + 1, **body})
            return 201, [self.rows[-1]]
        assert method == "PATCH" and "id" in query, (method, query)  # never update the whole table
        for row in rows:
            row.update(body)
        return 200, rows


@pytest.fixture
def fake(tmp_path, monkeypatch):
    state = Fake()

    class Handler(BaseHTTPRequestHandler):
        def answer(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length)) if length else None
            status, data = state.handle(self.command, urlparse(self.path), body)
            data = json.dumps(data).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = do_PATCH = answer

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setenv("NOTES_LOCAL_DIR", str(tmp_path))
    monkeypatch.setenv("SUPABASE_URL", base)
    monkeypatch.setenv("SLACK_WEBHOOK_URL", base + "/slack")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setenv("ANTHROPIC_API_URL", base)
    monkeypatch.setenv("ANTHROPIC_BASE_URL", base)

    import vector_store
    from openai import OpenAI
    from supabase import create_client
    monkeypatch.setattr(vector_store, "SUPABASE_URL", base)  # read when the module loads
    monkeypatch.setattr(vector_store, "SUPABASE_SERVICE_KEY", "test")
    monkeypatch.setattr(vector_store, "_openai_client", OpenAI(api_key="test", base_url=base + "/v1", max_retries=0))
    monkeypatch.setattr(vector_store, "_supabase_client", create_client(base, "test.test.test"))
    state.notes = tmp_path
    yield state
    server.shutdown()


@pytest.fixture
def index(fake):
    return lambda: json.loads((fake.notes / "processed_videos.json").read_text())["videos"]
