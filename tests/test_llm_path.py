"""The real-API code path, with the Anthropic client mocked (tests never call the API)."""

import json
from types import SimpleNamespace as NS

import pytest

from app import db, engine, llm, orchestrator
from tests.test_flow import _planned, _project, _run_to_completion, _status


class FakeStream:
    def __init__(self, msg):
        self.msg = msg

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get_final_message(self):
        return self.msg


def _msg(text, stop="end_turn", citations=None, searches=0):
    block = NS(type="text", text=text, citations=citations or [])
    usage = NS(input_tokens=1000, output_tokens=500, cache_creation_input_tokens=0, cache_read_input_tokens=0,
               server_tool_use=NS(web_search_requests=searches))
    return NS(content=[block], stop_reason=stop, usage=usage, model="claude-opus-5-5", container=None)


class FakeClient:
    def __init__(self, msgs):
        self.msgs = list(msgs)
        self.calls = []
        self.beta = NS(messages=NS(stream=self.stream))

    def stream(self, **kw):
        self.calls.append(kw)
        return FakeStream(self.msgs.pop(0))


def test_call_resumes_paused_turns_and_collects_sources(monkeypatch):
    cite = NS(url="https://example.org/a", title="Source A")
    fake = FakeClient([_msg("part one ", stop="pause_turn", searches=2), _msg("part two", citations=[cite], searches=1)])
    monkeypatch.setattr(llm, "client", lambda: fake)
    r = llm.call("claude-opus-5-5", "sys", "user", web_search=True)
    assert len(fake.calls) == 2
    assert fake.calls[1]["messages"][-1]["role"] == "assistant"  # paused content sent back, no extra user turn
    assert fake.calls[0]["fallbacks"] == "default" and fake.calls[0]["thinking"] == {"type": "adaptive"}
    assert fake.calls[0]["tools"][0]["type"] == "web_search_20260318"
    assert "part one part two" in r.text and "https://example.org/a" in r.text
    assert r.searches == 3 and r.cost_usd == pytest.approx(2 * (1000 * 4 + 500 * 20) / 1e6 + 0.03)


def test_refusal_becomes_an_error(monkeypatch):
    monkeypatch.setattr(llm, "client", lambda: FakeClient([_msg("", stop="refusal")]))
    with pytest.raises(llm.LLMError, match="declined"):
        llm.call("claude-sonnet-5-5", "s", "u")


def test_real_mode_plan_and_jobs_with_mocked_claude(monkeypatch):
    """Runs a build task in non-dry-run mode with Claude mocked, exercising every real prompt builder."""
    db.set_setting("dry_run", False)
    prompts = []

    def fake_call(model, system, user, **kw):
        prompts.append(user)
        if kw.get("json_schema"):
            return llm.Result(text=json.dumps(orchestrator.dry_plan("Build a Bible web app")), model=model, cost_usd=0.01)
        text = "Did the work.\n=== FILE: src/main.py ===\nprint('hi')\n=== END FILE ===" if "=== FILE:" in user else "A document."
        return llm.Result(text=text, model=model, cost_usd=0.01)
    monkeypatch.setattr(llm, "call", fake_call)
    pid = _project(budget=50)
    tid = _planned(pid, "Build a Bible web app")
    engine.approve_plan(tid)
    _run_to_completion(tid)
    assert _status(tid) == "completed"
    assert any("Approved deliverables from earlier sectors" in p for p in prompts)
    assert any("Current project files" in p for p in prompts)  # security and QA see the code
    assert any("Combine your team's work" in p for p in prompts)
    assert llm.project_spent(pid) > 0
