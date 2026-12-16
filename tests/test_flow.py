"""End-to-end flows in dry-run mode: plan -> approval -> sectors in order -> deliverables."""

import io
import json
import time
import zipfile

import pytest

from app import db, engine, llm, orchestrator, outputs, publishing, sim

MONDAY_9_30 = 9 * 60 + 30  # day 0 is a Monday


def _project(budget=5.0):
    return db.ex("INSERT INTO projects(name, budget_usd, created_at) VALUES ('p', ?, ?)", (budget, db.now_iso()))


def _wait(pred, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.05)
    return False


def _planned(pid, text):
    tid = engine.create_task(pid, text)
    assert _wait(lambda: db.q1("SELECT status FROM tasks WHERE id=?", (tid,))["status"] == "plan_ready")
    return tid


class Sim:
    """Drives simulated time forward in 15-minute steps, like the clock loop does."""

    def __init__(self, start=MONDAY_9_30):
        self.now = start

    def run(self, until, max_steps=2000):
        for _ in range(max_steps):
            if until():
                return True
            self.now += 15
            engine.tick(self.now, 15)
            time.sleep(0.02)  # let job threads finish
        return False


def _status(tid):
    return db.q1("SELECT status FROM tasks WHERE id=?", (tid,))["status"]


def _waiting_stage(tid):
    return db.q1("SELECT * FROM stages WHERE task_id=? AND status='waiting_approval'", (tid,))


def _run_to_completion(tid, s=None):
    s = s or Sim()
    order = []
    for _ in range(12):
        assert s.run(lambda: _waiting_stage(tid) or _status(tid) in ("completed", "finalizing")), "stuck"
        st = _waiting_stage(tid)
        if not st:
            break
        order.append(st["sector"])
        engine.approve_stage(st["id"])
    assert _wait(lambda: _status(tid) == "completed")
    return order


def test_research_task_end_to_end():
    pid = _project()
    tid = _planned(pid, "Research the market for Bible apps")
    t = db.q1("SELECT * FROM tasks WHERE id=?", (tid,))
    plan = json.loads(t["plan_json"])
    assert plan["task_type"] == "research"
    sectors = [s["sector"] for s in plan["sectors"]]
    assert sectors == ["ai", "product"]  # only relevant sectors
    assert t["estimate_usd"] > 0
    # Nothing starts before the plan is approved.
    Sim().run(lambda: False, max_steps=20)
    assert db.q("SELECT * FROM assignments WHERE task_id=?", (tid,)) == []
    engine.approve_plan(tid)
    assert _run_to_completion(tid) == ["ai", "product"]
    report = db.q1("SELECT final_report FROM tasks WHERE id=?", (tid,))["final_report"]
    assert report.startswith("# Final report") and "AI Specialists" in report
    assert db.q("SELECT * FROM posts") == []


def test_build_task_produces_runnable_zip():
    pid = _project()
    tid = _planned(pid, "Build a Bible web app")
    engine.approve_plan(tid)
    assert _run_to_completion(tid) == ["product", "design", "engineering", "security"]
    t = db.q1("SELECT * FROM tasks WHERE id=?", (tid,))
    files = outputs.code_files(pid, tid)
    assert {"index.html", "app.js", "verses.json", "README.md", "tests/test_verses.py"} <= set(files)
    z = zipfile.ZipFile(io.BytesIO(outputs.task_zip(t)))
    names = z.namelist()
    assert f"task-{tid}/code/README.md" in names and f"task-{tid}/REPORT.md" in names


def test_growth_task_posts_need_their_own_approval_even_in_auto_mode():
    db.set_setting("auto_mode", True)
    pid = _project()
    tid = _planned(pid, "Grow the social media page for a Bible app")
    plan = json.loads(db.q1("SELECT plan_json FROM tasks WHERE id=?", (tid,))["plan_json"])
    assert plan["will_propose_posts"] and [s["sector"] for s in plan["sectors"]] == ["marketing", "social"]
    engine.approve_plan(tid)  # plan approval is still required in auto mode
    assert Sim().run(lambda: _status(tid) in ("completed", "finalizing"))
    assert _wait(lambda: _status(tid) == "completed")
    # Sectors were auto-approved, but every post still waits for approval.
    posts = db.q("SELECT * FROM posts WHERE task_id=?", (tid,))
    assert len(posts) == 3 and all(p["status"] == "needs_approval" for p in posts)
    assert publishing.publish_due() == []
    assert db.q("SELECT * FROM publish_log") == []
    csv_text = outputs.posts_csv(pid, tid)
    assert "date,platform,account,caption,hashtags" in csv_text and "needs_approval" in csv_text


def test_work_only_progresses_at_the_office():
    pid = _project()
    tid = _planned(pid, "Research the market for Bible apps")
    engine.approve_plan(tid)
    night = 2 * 60  # 02:00 Monday: everyone is asleep
    s = Sim(start=night)
    for _ in range(10):
        s.now += 15
        engine.tick(s.now, 15)
    assert all(a["status"] == "queued" for a in db.q("SELECT * FROM assignments WHERE task_id=?", (tid,)))
    # Saturday daytime: weekends are off by default.
    sat = 5 * 1440 + 11 * 60
    assert not sim.is_working("ai_research", sat)
    assert sim.is_working("ai_research", 10 * 60 + 30)


def test_redo_at_sector_and_agent_level_and_edit():
    pid = _project()
    tid = _planned(pid, "Research the market for Bible apps")
    engine.approve_plan(tid)
    s = Sim()
    assert s.run(lambda: _waiting_stage(tid))
    st = _waiting_stage(tid)
    engine.redo_stage(st["id"], "Add a pricing comparison")
    assert db.q1("SELECT status FROM stages WHERE id=?", (st["id"],))["status"] == "redo"
    assert s.run(lambda: _waiting_stage(tid))
    work = db.q("SELECT * FROM assignments WHERE stage_id=? AND kind='work'", (st["id"],))
    assert all("pricing comparison" in a["output"] for a in work)
    # Agent-level redo sends the sector back to working, then the lead re-combines.
    engine.redo_assignment(work[0]["id"], "More detail please")
    assert db.q1("SELECT status FROM stages WHERE id=?", (st["id"],))["status"] == "working"
    assert s.run(lambda: _waiting_stage(tid))
    # Agent-level approve and edit, then sector edit and approve.
    a = db.q1("SELECT * FROM assignments WHERE stage_id=? AND kind='work' ORDER BY id LIMIT 1", (st["id"],))
    engine.edit_assignment(a["id"], "Edited by me")
    engine.approve_assignment(a["id"])
    engine.edit_stage(st["id"], "Final edited deliverable")
    engine.approve_stage(st["id"])
    assert db.q1("SELECT combined_output FROM stages WHERE id=?", (st["id"],))["combined_output"] == "Final edited deliverable"


def test_follow_up_task_receives_earlier_approved_outputs():
    pid = _project()
    tid = _planned(pid, "Research the market for Bible apps")
    engine.approve_plan(tid)
    _run_to_completion(tid)
    st = db.q1("SELECT * FROM stages WHERE task_id=? ORDER BY idx LIMIT 1", (tid,))
    tid2 = _planned(pid, "Now create the launch social media plan")
    ctx = orchestrator.project_context(pid, tid2, include_code=False)
    assert "Earlier task: Research the market for Bible apps" in ctx
    assert st["combined_output"].split("\n")[0] in ctx


def test_spending_limit_pauses_the_run(monkeypatch):
    db.set_setting("dry_run", False)
    monkeypatch.setattr(orchestrator, "plan", lambda task, s: (orchestrator.dry_plan(task["text"]), 0.0))
    pid = _project(budget=0.01)
    tid = _planned(pid, "Research the market for Bible apps")
    engine.approve_plan(tid)
    called = []
    monkeypatch.setattr(llm, "call", lambda *a, **k: called.append(1))
    Sim().run(lambda: _status(tid) == "budget_paused", max_steps=50)
    assert _status(tid) == "budget_paused"
    assert "Spending limit" in db.q1("SELECT status_note FROM tasks WHERE id=?", (tid,))["status_note"]
    assert called == []  # stopped before going over the limit


def test_plan_edit_removes_sector_and_reestimates():
    pid = _project()
    tid = _planned(pid, "Build a Bible web app")
    plan = json.loads(db.q1("SELECT plan_json FROM tasks WHERE id=?", (tid,))["plan_json"])
    before = db.q1("SELECT estimate_usd FROM tasks WHERE id=?", (tid,))["estimate_usd"]
    plan["sectors"] = [s for s in plan["sectors"] if s["sector"] != "security"]
    res = engine.update_plan(tid, plan)
    assert [s["sector"] for s in res["plan"]["sectors"]] == ["product", "design", "engineering"]
    assert res["estimate"]["usd"] < before
