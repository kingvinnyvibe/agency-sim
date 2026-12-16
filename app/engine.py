"""The work engine: plans, sectors, assignments and approvals, driven by the simulated clock.

An agent only advances a job while it is at its own office during work hours. The Claude API call for a
job starts when the agent first sits down to it; the result is delivered once the agent has also spent the
job's simulated working time on it. Life simulation itself never calls the API.
"""

import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import agents as agents_mod
from . import config, db, llm, orchestrator, outputs, publishing, sim

log = logging.getLogger("agency.engine")
_pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="claude")
_engine_lock = threading.RLock()


# ---------------------------------------------------------------- clock
class Clock:
    """Simulated time, in minutes since day 0 06:00 Monday... persisted every few seconds."""

    def __init__(self):
        self.minutes = float(db.get_setting("sim_minutes"))
        self.speed = float(db.get_setting("speed"))
        self._last = time.monotonic()
        self._saved = time.monotonic()

    def tick(self) -> float:
        now = time.monotonic()
        dt = now - self._last
        self._last = now
        delta = dt * self.speed
        self.minutes += delta
        if now - self._saved > 5:
            self.save()
        return delta

    def save(self):
        db.set_setting("sim_minutes", self.minutes)
        self._saved = time.monotonic()

    def set_speed(self, speed: float):
        self.tick()
        self.speed = float(speed)
        db.set_setting("speed", self.speed)


clock: Clock | None = None


def get_clock() -> Clock:
    global clock
    if clock is None:
        clock = Clock()
    return clock


# ---------------------------------------------------------------- tasks and plans
def create_task(project_id: int, text: str) -> int:
    tid = db.ex("INSERT INTO tasks(project_id, text, status, created_at) VALUES (?,?, 'planning', ?)",
                (project_id, text.strip(), db.now_iso()))
    _pool.submit(_plan_task, tid)
    return tid


def _plan_task(task_id: int):
    task = db.q1("SELECT * FROM tasks WHERE id=?", (task_id,))
    settings = db.all_settings()
    try:
        p, _ = orchestrator.plan(task, settings)
        est = orchestrator.estimate(p, settings)
        db.ex("UPDATE tasks SET status='plan_ready', task_type=?, plan_json=?, estimate_usd=?, status_note=NULL WHERE id=?",
              (p["task_type"], json.dumps(p), est["usd"], task_id))
    except Exception as e:  # noqa: BLE001
        log.exception("planning failed")
        db.ex("UPDATE tasks SET status='plan_error', status_note=? WHERE id=?", (str(e)[:500], task_id))


def replan(task_id: int):
    db.ex("UPDATE tasks SET status='planning', status_note=NULL WHERE id=? AND status IN ('plan_ready','plan_error')", (task_id,))
    _pool.submit(_plan_task, task_id)


def update_plan(task_id: int, plan: dict) -> dict:
    task = db.q1("SELECT * FROM tasks WHERE id=?", (task_id,))
    if task["status"] != "plan_ready":
        raise ValueError("the plan can only be edited before it is approved")
    p = orchestrator.clean_plan(plan)
    if not p["sectors"]:
        raise ValueError("the plan needs at least one sector with one agent")
    est = orchestrator.estimate(p, db.all_settings())
    db.ex("UPDATE tasks SET plan_json=?, task_type=?, estimate_usd=? WHERE id=?", (json.dumps(p), p["task_type"], est["usd"], task_id))
    return {"plan": p, "estimate": est}


def approve_plan(task_id: int):
    with db.tx() as c:
        t = c.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not t or t["status"] != "plan_ready":
            raise ValueError("this plan is not waiting for approval")
        p = json.loads(t["plan_json"])
        c.execute("INSERT INTO approvals(kind, ref_id, content_hash, note, approved_at) VALUES ('plan', ?, NULL, 'plan approved', ?)",
                  (task_id, db.now_iso()))
        for i, s in enumerate(p["sectors"]):
            lead = agents_mod.sector_lead(s["sector"])
            sid = c.execute("INSERT INTO stages(task_id, idx, sector, goal, status, lead_agent_id) VALUES (?,?,?,?,?,?)",
                            (task_id, i, s["sector"], s["goal"], "queued" if i == 0 else "idle", lead["id"])).lastrowid
            for a in s["assignments"]:
                c.execute("INSERT INTO assignments(project_id, task_id, stage_id, agent_id, kind, step, instructions, output_type,"
                          " status, sim_required, updated_at) VALUES (?,?,?,?, 'work', ?,?,?, 'queued', ?, ?)",
                          (t["project_id"], task_id, sid, a["agent_id"], a["step"], a["instructions"], a["output_type"],
                           orchestrator.SIM_MINUTES[a["output_type"]], db.now_iso()))
        c.execute("UPDATE tasks SET status='running', status_note=NULL WHERE id=?", (task_id,))


def cancel_task(task_id: int):
    db.ex("UPDATE tasks SET status='cancelled' WHERE id=? AND status NOT IN ('completed')", (task_id,))
    db.ex("UPDATE assignments SET status='error', error='task cancelled' WHERE task_id=? AND status IN ('queued','working','redo')", (task_id,))


# ---------------------------------------------------------------- budget
def _job_estimate(a: dict, settings: dict) -> float:
    ag = agents_mod.get(a["agent_id"])
    model, _ = orchestrator.model_for(ag, a["output_type"], a["kind"], settings)
    pin, pout = config.price_for(model)
    out = {"code": 30000, "posts": 6000, "document": 6000}[a["output_type"] or "document"]
    if a["kind"] == "post_revision":
        out = 1500
    return 30000 / 1e6 * pin + out * 1.6 / 1e6 * pout


def budget_ok(project_id: int, extra: float, settings: dict) -> tuple[bool, str]:
    if settings["dry_run"]:
        return True, ""
    proj = db.q1("SELECT * FROM projects WHERE id=?", (project_id,))
    spent = llm.project_spent(project_id)
    if spent + extra > proj["budget_usd"]:
        return False, (f"Spending limit reached: ${spent:.2f} spent of ${proj['budget_usd']:.2f} for this project; the next job "
                       f"would cost about ${extra:.2f}. Raise the limit to continue.")
    g = settings.get("global_budget")
    if g is not None and llm.global_spent() + extra > float(g):
        return False, f"Global spending limit of ${float(g):.2f} reached. Raise it in Settings to continue."
    return True, ""


def resume_budget(task_id: int, new_budget: float | None):
    t = db.q1("SELECT * FROM tasks WHERE id=?", (task_id,))
    if new_budget is not None:
        db.ex("UPDATE projects SET budget_usd=? WHERE id=?", (float(new_budget), t["project_id"]))
    db.ex("UPDATE tasks SET status='running', status_note=NULL WHERE id=? AND status='budget_paused'", (task_id,))


# ---------------------------------------------------------------- running jobs
def _run_job(assignment_id: int, attempt: int):
    a = db.q1("SELECT * FROM assignments WHERE id=?", (assignment_id,))
    settings = db.all_settings()
    agent = agents_mod.get(a["agent_id"])
    try:
        if settings["dry_run"]:
            time.sleep(0.2)
            text, cost = orchestrator.dry_output(a), 0.0
            truncated = False
        else:
            system, user = orchestrator.job_prompt(a, settings)
            model, effort = orchestrator.model_for(agent, a["output_type"], a["kind"], settings)
            stage = db.q1("SELECT * FROM stages WHERE id=?", (a["stage_id"],)) if a["stage_id"] else None
            search = bool(settings.get("web_search")) and a["output_type"] == "document" and \
                stage is not None and stage["sector"] in ("ai", "product", "marketing", "sales", "finance")
            code = a["output_type"] == "code" or (a["kind"] == "combine" and db.q1(
                "SELECT 1 FROM assignments WHERE stage_id=? AND output_type='code'", (a["stage_id"],)))
            r = llm.call(model, system, user, effort=effort, max_tokens=64000 if code else 32000, web_search=search)
            llm.record_usage(a["project_id"], a["task_id"], a["id"], r)
            text, cost, truncated = r.text, r.cost_usd, r.truncated
        files = outputs.parse_files(text)
        posts = outputs.parse_posts(text)
        with db.tx() as c:
            cur = c.execute("SELECT attempt FROM assignments WHERE id=?", (assignment_id,)).fetchone()
            if not cur or cur["attempt"] != attempt:
                return  # a redo or cancel replaced this attempt
            err = "The output hit the length limit and may be incomplete. Use Redo, or edit it." if truncated else None
            c.execute("UPDATE assignments SET api_state='done', output=?, files_json=?, posts_json=?, error=?, cost_usd=cost_usd+?,"
                      " updated_at=? WHERE id=?",
                      (text, json.dumps(files) if files else None, json.dumps(posts) if posts else None, err, cost,
                       db.now_iso(), assignment_id))
    except Exception as e:  # noqa: BLE001
        log.warning("job %s failed: %s", assignment_id, e)
        db.ex("UPDATE assignments SET api_state='error', error=?, updated_at=? WHERE id=? AND attempt=?",
              (str(e)[:500], db.now_iso(), assignment_id, attempt))


def agent_load(agent_id: str) -> int:
    return db.q1("SELECT COUNT(*) n FROM assignments WHERE agent_id=? AND status='working'", (agent_id,))["n"]


def _process(a: dict, now: float, delta: float, settings: dict, task: dict | None) -> bool:
    """Advance one job. Returns False if the task was paused for budget."""
    agent = agents_mod.get(a["agent_id"])
    if not agent:
        db.ex("UPDATE assignments SET status='error', error='agent no longer exists' WHERE id=?", (a["id"],))
        return True
    at_work = sim.is_working(agent["id"], now, settings)
    if a["status"] in ("queued", "redo"):
        if not at_work or agent_load(agent["id"]) >= agent["workload"]:
            return True
        ok, why = budget_ok(a["project_id"], _job_estimate(a, settings), settings)
        if not ok:
            if task:
                db.ex("UPDATE tasks SET status='budget_paused', status_note=? WHERE id=?", (why, task["id"]))
            return False
        attempt = a["attempt"] + 1
        db.ex("UPDATE assignments SET status='working', api_state='running', attempt=?, sim_progress=0, error=NULL, updated_at=? WHERE id=?",
              (attempt, db.now_iso(), a["id"]))
        _pool.submit(_run_job, a["id"], attempt)
        return True
    if a["status"] == "working":
        if at_work and a["sim_progress"] < a["sim_required"]:
            db.ex("UPDATE assignments SET sim_progress=MIN(sim_required, sim_progress+?) WHERE id=?", (delta, a["id"]))
            a["sim_progress"] = min(a["sim_required"], a["sim_progress"] + delta)
        if a["api_state"] == "error":
            db.ex("UPDATE assignments SET status='error' WHERE id=?", (a["id"],))
        elif a["api_state"] == "done" and a["sim_progress"] >= a["sim_required"]:
            if a["kind"] == "post_revision":
                items = json.loads(a["posts_json"] or "[]")
                if items:
                    publishing.apply_revision(a["post_id"], items[0], a["agent_id"])
                    db.ex("UPDATE assignments SET status='done' WHERE id=?", (a["id"],))
                else:
                    db.ex("UPDATE assignments SET status='error', error='No revised post was found in the output.' WHERE id=?", (a["id"],))
            else:
                db.ex("UPDATE assignments SET status='done' WHERE id=?", (a["id"],))
    return True


def tick(now: float, delta: float):
    """One engine step. now/delta are simulated minutes."""
    with _engine_lock:
        settings = db.all_settings()
        for task in db.q("SELECT * FROM tasks WHERE status='running' ORDER BY id"):
            _advance_task(task, now, delta, settings)
        for a in db.q("SELECT * FROM assignments WHERE kind='post_revision' AND status IN ('queued','working')"):
            _process(a, now, delta, settings, None)


def _advance_task(task: dict, now: float, delta: float, settings: dict):
    stage = db.q1("SELECT * FROM stages WHERE task_id=? AND status!='done' ORDER BY idx LIMIT 1", (task["id"],))
    if not stage:
        _complete_task(task)
        return
    if stage["status"] == "waiting_approval":
        if settings.get("auto_mode"):
            approve_stage(stage["id"], note="auto-approved (run all automatically)")
        return
    if stage["status"] in ("idle", "queued", "redo"):
        db.ex("UPDATE stages SET status='working' WHERE id=?", (stage["id"],))
    work = db.q("SELECT * FROM assignments WHERE stage_id=? AND kind='work' ORDER BY step, id", (stage["id"],))
    pending = [a for a in work if a["status"] not in ("done", "approved")]
    if pending:
        step = min(a["step"] for a in pending)
        for a in pending:
            if a["step"] == step and a["status"] != "error":
                if not _process(a, now, delta, settings, task):
                    return
        return
    # All team work is done: the lead combines (only when more than one agent worked).
    if len(work) == 1:
        _to_review(stage, work[0]["output"])
        return
    combine = db.q1("SELECT * FROM assignments WHERE stage_id=? AND kind='combine' ORDER BY id DESC LIMIT 1", (stage["id"],))
    if not combine:
        out_type = "code" if any(a["output_type"] == "code" for a in work) else \
            "posts" if any(a["output_type"] == "posts" for a in work) else "document"
        db.ex("INSERT INTO assignments(project_id, task_id, stage_id, agent_id, kind, step, instructions, output_type, status,"
              " sim_required, notes, updated_at) VALUES (?,?,?,?, 'combine', 99, 'Combine the team outputs', ?, 'queued', 90, ?, ?)",
              (task["project_id"], task["id"], stage["id"], stage["lead_agent_id"], out_type, stage["notes"], db.now_iso()))
        return
    if combine["status"] in ("done", "approved"):
        _to_review(stage, combine["output"])
    elif combine["status"] != "error":
        _process(combine, now, delta, settings, task)


def _to_review(stage: dict, output: str):
    db.ex("UPDATE stages SET status='waiting_approval', combined_output=? WHERE id=?", (output, stage["id"]))


def _complete_task(task: dict):
    db.ex("UPDATE tasks SET status='finalizing' WHERE id=? AND status='running'", (task["id"],))

    def work():
        settings = db.all_settings()
        try:
            report, _ = orchestrator.final_report(db.q1("SELECT * FROM tasks WHERE id=?", (task["id"],)), settings)
        except Exception as e:  # noqa: BLE001
            report = outputs.task_markdown(task) + f"\n\n_The executive summary could not be written: {e}_"
        db.ex("UPDATE tasks SET status='completed', final_report=?, completed_at=? WHERE id=?", (report, db.now_iso(), task["id"]))
    _pool.submit(work)


# ---------------------------------------------------------------- approvals, edits, redo
def approve_stage(stage_id: int, note: str = "approved"):
    """Approve a sector's work. This never approves posts: proposed posts enter the post queue as needs_approval."""
    with _engine_lock:
        st = db.q1("SELECT * FROM stages WHERE id=?", (stage_id,))
        if not st or st["status"] != "waiting_approval":
            raise ValueError("this sector is not waiting for approval")
        task = db.q1("SELECT * FROM tasks WHERE id=?", (st["task_id"],))
        work = db.q("SELECT * FROM assignments WHERE stage_id=? AND kind='work' ORDER BY step, id", (stage_id,))
        combine = db.q1("SELECT * FROM assignments WHERE stage_id=? AND kind='combine' ORDER BY id DESC LIMIT 1", (stage_id,))
        files = {}
        for a in work:
            if a["files_json"]:
                files.update(json.loads(a["files_json"]))
        if combine and combine["files_json"]:
            files.update(json.loads(combine["files_json"]))
        if files:
            outputs.write_code(task["project_id"], task["id"], files)
        source = combine if combine and combine["posts_json"] else None
        post_items = [(source["agent_id"], p) for p in json.loads(source["posts_json"])] if source else \
            [(a["agent_id"], p) for a in work if a["posts_json"] for p in json.loads(a["posts_json"])]
        for agent_id, item in post_items:
            publishing.create(task["project_id"], task["id"], agent_id, item)
        with db.tx() as c:
            c.execute("INSERT INTO approvals(kind, ref_id, note, approved_at) VALUES ('stage', ?, ?, ?)", (stage_id, note, db.now_iso()))
            c.execute("UPDATE stages SET status='done', approved_at=? WHERE id=?", (db.now_iso(), stage_id))
            c.execute("UPDATE assignments SET status='approved' WHERE stage_id=? AND status='done'", (stage_id,))
            c.execute("UPDATE stages SET status='queued' WHERE task_id=? AND idx=? AND status='idle'", (st["task_id"], st["idx"] + 1))


def edit_stage(stage_id: int, text: str):
    st = db.q1("SELECT * FROM stages WHERE id=?", (stage_id,))
    if st["status"] != "waiting_approval":
        raise ValueError("only a sector waiting for approval can be edited")
    db.ex("UPDATE stages SET combined_output=? WHERE id=?", (text, stage_id))
    combine = db.q1("SELECT * FROM assignments WHERE stage_id=? AND kind='combine' ORDER BY id DESC LIMIT 1", (stage_id,))
    target = combine or db.q1("SELECT * FROM assignments WHERE stage_id=? AND kind='work'", (stage_id,))
    if target:
        _set_output(target["id"], text)


def _set_output(assignment_id: int, text: str):
    files = outputs.parse_files(text)
    posts = outputs.parse_posts(text)
    db.ex("UPDATE assignments SET output=?, files_json=?, posts_json=?, edited=1, updated_at=? WHERE id=?",
          (text, json.dumps(files) if files else None, json.dumps(posts) if posts else None, db.now_iso(), assignment_id))


def redo_stage(stage_id: int, notes: str):
    with _engine_lock:
        st = db.q1("SELECT * FROM stages WHERE id=?", (stage_id,))
        if st["status"] != "waiting_approval":
            raise ValueError("only a sector waiting for approval can be sent back")
        with db.tx() as c:
            c.execute("UPDATE assignments SET status='redo', api_state='none', sim_progress=0, notes=?, attempt=attempt+1 "
                      "WHERE stage_id=? AND kind='work'", (notes, stage_id))
            c.execute("DELETE FROM assignments WHERE stage_id=? AND kind='combine'", (stage_id,))
            c.execute("UPDATE stages SET status='redo', notes=?, combined_output=NULL WHERE id=?", (notes, stage_id))


def approve_assignment(assignment_id: int):
    a = db.q1("SELECT * FROM assignments WHERE id=?", (assignment_id,))
    if a["status"] != "done":
        raise ValueError("only finished work can be approved")
    db.ex("UPDATE assignments SET status='approved' WHERE id=?", (assignment_id,))
    db.ex("INSERT INTO approvals(kind, ref_id, note, approved_at) VALUES ('assignment', ?, 'approved', ?)", (assignment_id, db.now_iso()))


def edit_assignment(assignment_id: int, text: str):
    a = db.q1("SELECT * FROM assignments WHERE id=?", (assignment_id,))
    st = db.q1("SELECT * FROM stages WHERE id=?", (a["stage_id"],)) if a["stage_id"] else None
    if a["status"] not in ("done", "approved", "error") or (st and st["status"] == "done"):
        raise ValueError("this output can't be edited now")
    _set_output(assignment_id, text)
    if a["status"] == "error":
        db.ex("UPDATE assignments SET status='done', api_state='done', error=NULL WHERE id=?", (assignment_id,))
    if st and st["status"] == "waiting_approval" and a["kind"] == "combine":
        db.ex("UPDATE stages SET combined_output=? WHERE id=?", (text, st["id"]))
    elif st and st["status"] == "waiting_approval" and db.q1("SELECT COUNT(*) n FROM assignments WHERE stage_id=? AND kind='work'", (st["id"],))["n"] == 1:
        db.ex("UPDATE stages SET combined_output=? WHERE id=?", (text, st["id"]))


def redo_assignment(assignment_id: int, notes: str):
    """Redo one agent's work. If its sector was waiting for approval, the lead re-combines afterwards."""
    with _engine_lock:
        a = db.q1("SELECT * FROM assignments WHERE id=?", (assignment_id,))
        st = db.q1("SELECT * FROM stages WHERE id=?", (a["stage_id"],)) if a["stage_id"] else None
        if st and st["status"] == "done":
            raise ValueError("this sector is already approved")
        if a["status"] in ("queued", "redo"):
            raise ValueError("this work hasn't started yet")
        with db.tx() as c:
            c.execute("UPDATE assignments SET status='redo', api_state='none', sim_progress=0, notes=?, attempt=attempt+1 WHERE id=?",
                      (notes, assignment_id))
            if st and a["kind"] == "work":
                c.execute("DELETE FROM assignments WHERE stage_id=? AND kind='combine'", (st["id"],))
            if st and st["status"] == "waiting_approval":
                c.execute("UPDATE stages SET status='working', combined_output=NULL WHERE id=?", (st["id"],))
