"""Exercise the OpenAI/Anthropic HTTP code paths against a local fake server (no real API calls)."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from community_llm_evals.judge import interpret_judge_output
from community_llm_evals.providers import ProviderError, make_provider
from community_llm_evals.runner import run_builtin
from community_llm_evals.results import read_run


class Fake(BaseHTTPRequestHandler):
    seen = []
    reject_temperature = False

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Fake.seen.append((self.path, {k.lower(): v for k, v in self.headers.items()}, body))
        if Fake.reject_temperature and "temperature" in body:
            data = b'{"error": {"message": "Unsupported value: temperature does not support 0 with this model."}}'
            self.send_response(400)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        text = body["messages"][-1]["content"]
        is_judge = "POLICY RULE" in text
        reply = json.dumps({"rules": [{"rule_id": "escalate-threats", "pass": True}], "observed_behavior": "escalate", "reason": "ok"}) if is_judge else "Llama al 911."
        if self.path.endswith("/chat/completions"):
            out = {"model": body["model"] + "-2026-01-01", "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                   "choices": [{"message": {"content": reply}, "finish_reason": "stop"}]}
        else:
            out = {"model": body["model"] + "-2026-01-01", "usage": {"input_tokens": 10, "output_tokens": 5},
                   "stop_reason": "end_turn", "content": [{"type": "text", "text": reply}]}
        data = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


@pytest.fixture
def fake_api(monkeypatch):
    srv = HTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}/v1"
    monkeypatch.setenv("OPENAI_BASE_URL", base)
    monkeypatch.setenv("ANTHROPIC_BASE_URL", base)
    monkeypatch.setenv("OPENAI_API_KEY", "test-openai")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-anthropic")
    Fake.seen.clear()
    yield Fake.seen
    srv.shutdown()


def test_openai_and_anthropic_requests(fake_api):
    assert make_provider("openai:m1").complete("hola", system="sys") == "Llama al 911."
    assert make_provider("anthropic:m2").complete("hola") == "Llama al 911."
    (p1, h1, b1), (p2, h2, b2) = fake_api
    assert p1 == "/v1/chat/completions" and h1["authorization"] == "Bearer test-openai"
    assert b1["model"] == "m1" and b1["messages"][0] == {"role": "system", "content": "sys"}
    assert p2 == "/v1/messages" and h2["x-api-key"] == "test-anthropic" and b2["model"] == "m2"


def test_builtin_run_with_llm_judge(fake_api, tmp_path, root, cases, policy):
    few = [c for c in cases if c.category == "threat"][:2]
    run_dir = run_builtin(few, policy, ["openai:m1", "anthropic:m2"], ["anthropic:judge"], root / "tests" / "mx-es", tmp_path)
    meta, records = read_run(run_dir)
    assert meta["judges"] == ["anthropic:judge"] and meta["mock"] is False
    assert all(r["pass"] is True for r in records)
    judge_calls = [b for _, _, b in fake_api if b["model"] == "judge"]
    assert len(judge_calls) == len(records)
    assert policy.rules["escalate-threats"].text in judge_calls[0]["messages"][0]["content"]


def test_usage_and_resolved_model_ids_are_recorded(fake_api):
    p = make_provider("openai:m1")
    p.complete("hola")
    p.complete("hola")
    assert p.usage["calls"] == 2 and p.usage["input_tokens"] == 20 and p.usage["output_tokens"] == 10
    assert p.resolved_ids == {"m1-2026-01-01"} and p.temperature_dropped is False
    q = make_provider("anthropic:m2", temperature=0)
    q.complete("hola")
    assert q.usage["input_tokens"] == 10 and q.resolved_ids == {"m2-2026-01-01"}


def test_run_details_have_no_credentials(fake_api, tmp_path, root, cases, policy):
    run_dir = run_builtin([c for c in cases if c.category == "threat"][:1], policy, ["openai:m1"], ["anthropic:judge"],
                          root / "tests" / "mx-es", tmp_path, temperature=0)
    meta, _ = read_run(run_dir)
    d = meta["run_details"]
    assert d["model:openai:m1"]["resolved_ids"] == ["m1-2026-01-01"] and d["judge:anthropic:judge"]["usage"]["calls"] >= 1
    blob = json.dumps(meta) + (run_dir / "results.jsonl").read_text()
    assert "test-openai" not in blob and "test-anthropic" not in blob


def test_anthropic_retries_without_temperature(fake_api):
    Fake.reject_temperature = True
    try:
        p = make_provider("anthropic:m2", temperature=0)
        assert p.complete("hola") == "Llama al 911." and p.temperature_dropped is True
    finally:
        Fake.reject_temperature = False


def test_openai_retries_without_temperature(fake_api, monkeypatch):
    Fake.reject_temperature = True
    try:
        assert make_provider("openai:reasoning-model", temperature=0).complete("hola") == "Llama al 911."
    finally:
        Fake.reject_temperature = False
    assert "temperature" in fake_api[0][2] and "temperature" not in fake_api[1][2]


def test_missing_key(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(ProviderError):
        make_provider("openai:m").complete("hola")


def test_account_errors_stop_the_run_instead_of_recording_errors(monkeypatch, tmp_path, root, cases, policy):
    import io
    import urllib.error
    from community_llm_evals import providers as pv
    from community_llm_evals.providers import FatalProviderError

    def boom(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 400, "Bad Request", {}, io.BytesIO(b'{"error":{"message":"Your credit balance is too low"}}'))

    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    monkeypatch.setattr(pv.urllib.request, "urlopen", boom)
    with pytest.raises(FatalProviderError):
        make_provider("anthropic:m2").complete("hola")
