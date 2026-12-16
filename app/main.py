"""FastAPI app: REST API for the UI plus three background loops (clock, work engine, real-time publisher)."""

import asyncio
import json
import logging
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Body, FastAPI, File, HTTPException, UploadFile
from fastapi.responses import HTMLResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles

from . import agents as agents_mod
from . import auth, config, db, engine, llm, orchestrator, outputs, publishing, secrets_store, sim
from .platforms import CLIENTS

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("agency")


async def _clock_loop():
    clk = engine.get_clock()
    last = clk.minutes
    while True:
        await asyncio.sleep(1.0)
        clk.tick()
        now = clk.minutes
        delta, last = now - last, now
        if delta <= 0:
            continue
        # Large jumps (fast-forward) are split so work only counts during office time.
        steps = max(1, int(delta // 15) + 1)
        try:
            for i in range(steps):
                t = now - delta + delta * (i + 1) / steps
                await asyncio.to_thread(engine.tick, t, delta / steps)
        except Exception:  # noqa: BLE001
            log.exception("engine tick failed")


async def _publisher_loop():
    while True:
        await asyncio.sleep(5)
        try:
            await asyncio.to_thread(publishing.publish_due)
        except Exception:  # noqa: BLE001
            log.exception("publisher failed")


@asynccontextmanager
async def lifespan(app: FastAPI):
    auth.check_startup()
    db.init()
    agents_mod.load()
    db.ex("UPDATE assignments SET status='queued', api_state='none' WHERE status='working'")  # resume after restart
    db.ex("UPDATE posts SET status='failed', error='app stopped while publishing; check the platform before re-approving' "
          "WHERE status='publishing'")
    tasks = [asyncio.create_task(_clock_loop()), asyncio.create_task(_publisher_loop())]
    yield
    engine.get_clock().save()
    for t in tasks:
        t.cancel()


app = FastAPI(title="AI Agency Life Simulator", lifespan=lifespan)
app.middleware("http")(auth.middleware)
app.get("/login", response_class=HTMLResponse)(auth.login_page)
app.post("/login")(auth.login_submit)
app.get("/logout")(auth.logout)


def bad(msg, code=400):
    raise HTTPException(code, msg)


# ---------------------------------------------------------------- city and state
@app.get("/api/city")
def city():
    return sim.layout() | {"sectors": [{"id": s, "name": n, "color": c} for s, n, c in config.SECTORS]}


def _waiting_agents() -> set[str]:
    w = {r["agent_id"] for r in db.q("SELECT DISTINCT agent_id FROM posts WHERE status='needs_approval' AND agent_id IS NOT NULL")}
    w |= {r["lead_agent_id"] for r in db.q("SELECT lead_agent_id FROM stages WHERE status='waiting_approval'")}
    if db.q1("SELECT 1 FROM tasks WHERE status IN ('plan_ready','budget_paused')"):
        w.add("orchestrator")
    return w


def _counts() -> dict:
    work = db.q1("SELECT COUNT(*) n FROM stages WHERE status='waiting_approval'")["n"] + \
        db.q1("SELECT COUNT(*) n FROM tasks WHERE status IN ('plan_ready','budget_paused')")["n"]
    posts = db.q1("SELECT COUNT(*) n FROM posts WHERE status='needs_approval'")["n"]
    return {"work": work, "posts": posts, "total": work + posts}


@app.get("/api/state")
def state():
    clk = engine.get_clock()
    clk.tick()
    settings = db.all_settings()
    waiting = _waiting_agents()
    jobs = {r["agent_id"]: r for r in db.q(
        "SELECT a.agent_id, a.id, a.kind, a.sim_progress, a.sim_required, t.text FROM assignments a "
        "LEFT JOIN tasks t ON t.id=a.task_id WHERE a.status='working'")}
    out = []
    for a in agents_mod.all_agents().values():
        act = sim.activity(a, clk.minutes, settings)
        j = jobs.get(a["id"])
        out.append({"id": a["id"], "name": a["name"], "sector": a["sector"], "color": a["color"], "is_lead": a["is_lead"],
                    **act, "waiting": a["id"] in waiting,
                    "job": {"id": j["id"], "kind": j["kind"], "task": j["text"],
                            "progress": round(j["sim_progress"] / max(1, j["sim_required"]), 2)} if j else None})
    return {"sim_minutes": clk.minutes, "speed": clk.speed, "speeds": config.SPEEDS,
            "calendar": sim.calendar(clk.minutes, int(settings["season_days"])),
            "agents": out, "counts": _counts(), "publishing_paused": settings["publishing_paused"],
            "dry_run": settings["dry_run"], "auto_mode": settings["auto_mode"], "spent_total": round(llm.global_spent(), 4)}


@app.post("/api/speed")
def set_speed(body: dict = Body(...)):
    s = float(body.get("speed", 1))
    if s not in config.SPEEDS:
        bad("unknown speed")
    engine.get_clock().set_speed(s)
    return {"speed": s}


# ---------------------------------------------------------------- settings
SETTING_TYPES = {"dry_run": bool, "model_lead": str, "model_specialist": str, "effort_lead": str, "effort_specialist": str,
                 "default_project_budget": float, "global_budget": float, "web_search": bool, "auto_mode": bool,
                 "publishing_paused": bool, "weekends_off": bool, "season_days": int, "work_start": str, "work_end": str}


@app.get("/api/settings")
def get_settings():
    s = db.all_settings()
    return {k: s[k] for k in SETTING_TYPES} | {"secrets_backend": secrets_store.backend_name(),
                                                "api_key_present": bool(__import__("os").environ.get("ANTHROPIC_API_KEY")),
                                                "models": list(config.MODEL_PRICES),
                                                "login_enabled": bool(auth.password())}


@app.post("/api/settings")
def save_settings(body: dict = Body(...)):
    for k, v in body.items():
        if k not in SETTING_TYPES:
            continue
        if k == "global_budget" and v in (None, ""):
            db.set_setting(k, None)
            continue
        try:
            v = SETTING_TYPES[k](v)
        except (TypeError, ValueError):
            bad(f"invalid value for {k}")
        if k in ("work_start", "work_end"):
            try:
                sim.parse_hhmm(v)
            except ValueError:
                bad(f"{k} must be HH:MM")
        if k.startswith("effort") and v not in ("low", "medium", "high", "xhigh", "max"):
            bad("effort must be low, medium, high, xhigh or max")
        db.set_setting(k, v)
    return get_settings()


# ---------------------------------------------------------------- projects and tasks
@app.get("/api/projects")
def list_projects():
    rows = db.q("SELECT * FROM projects ORDER BY id DESC")
    for r in rows:
        r["spent"] = round(llm.project_spent(r["id"]), 4)
        r["tasks"] = db.q1("SELECT COUNT(*) n FROM tasks WHERE project_id=?", (r["id"],))["n"]
    return rows


@app.post("/api/projects")
def create_project(body: dict = Body(...)):
    name = (body.get("name") or "").strip() or "Untitled project"
    budget = body.get("budget_usd") or db.get_setting("default_project_budget")
    pid = db.ex("INSERT INTO projects(name, budget_usd, created_at) VALUES (?,?,?)", (name, float(budget), db.now_iso()))
    if body.get("task"):
        engine.create_task(pid, body["task"])
    return {"id": pid}


@app.post("/api/projects/{pid}")
def update_project(pid: int, body: dict = Body(...)):
    if "budget_usd" in body:
        db.ex("UPDATE projects SET budget_usd=? WHERE id=?", (float(body["budget_usd"]), pid))
    if body.get("name"):
        db.ex("UPDATE projects SET name=? WHERE id=?", (body["name"], pid))
    return project(pid)


@app.get("/api/projects/{pid}")
def project(pid: int):
    p = db.q1("SELECT * FROM projects WHERE id=?", (pid,))
    if not p:
        bad("no such project", 404)
    p["spent"] = round(llm.project_spent(pid), 4)
    p["tasks"] = [task_detail(t["id"], with_outputs=False) for t in db.q("SELECT id FROM tasks WHERE project_id=? ORDER BY id", (pid,))]
    p["posts"] = posts_for(pid)
    p["log"] = db.q("SELECT * FROM publish_log WHERE project_id=? ORDER BY id DESC", (pid,))
    return p


@app.post("/api/projects/{pid}/tasks")
def new_task(pid: int, body: dict = Body(...)):
    text = (body.get("text") or "").strip()
    if not text:
        bad("describe the task")
    if not db.q1("SELECT 1 FROM projects WHERE id=?", (pid,)):
        bad("no such project", 404)
    return {"id": engine.create_task(pid, text)}


def task_detail(tid: int, with_outputs: bool = True) -> dict:
    t = db.q1("SELECT * FROM tasks WHERE id=?", (tid,))
    if not t:
        bad("no such task", 404)
    t["plan"] = json.loads(t["plan_json"]) if t["plan_json"] else None
    t.pop("plan_json", None)
    if not with_outputs:
        t.pop("final_report", None)
    settings = db.all_settings()
    if t["plan"]:
        t["estimate"] = orchestrator.estimate(t["plan"], settings)
    t["spent"] = round(float(db.q1("SELECT COALESCE(SUM(cost_usd),0) s FROM usage WHERE task_id=?", (tid,))["s"]), 4)
    t["stages"] = db.q("SELECT * FROM stages WHERE task_id=? ORDER BY idx", (tid,))
    cols = "*" if with_outputs else "id, stage_id, agent_id, kind, step, instructions, output_type, status, api_state, error, notes, edited, sim_progress, sim_required, cost_usd"
    asg = db.q(f"SELECT {cols} FROM assignments WHERE task_id=? AND kind!='post_revision' ORDER BY step, id", (tid,))
    for s in t["stages"]:
        s["sector_name"] = config.SECTOR_NAMES[s["sector"]]
        s["assignments"] = [a for a in asg if a["stage_id"] == s["id"]]
        if not with_outputs:
            s.pop("combined_output", None)
    t["has_code"] = bool(outputs.code_files(t["project_id"], tid))
    t["has_posts"] = bool(db.q1("SELECT 1 FROM posts WHERE task_id=?", (tid,)))
    return t


@app.get("/api/tasks/{tid}")
def get_task(tid: int):
    t = task_detail(tid)
    for s in t["stages"]:
        for a in s["assignments"]:
            if a.get("files_json"):
                a["files"] = sorted(json.loads(a["files_json"]))
            a["display"] = outputs.strip_files(a["output"] or "")
        s["display"] = outputs.strip_files(s["combined_output"] or "")
    t["code_files"] = sorted(outputs.code_files(t["project_id"], tid))
    return t


def _call(fn, *args):
    try:
        return fn(*args)
    except (ValueError, publishing.Refused) as e:
        bad(str(e))


@app.post("/api/tasks/{tid}/plan")
def edit_plan(tid: int, body: dict = Body(...)):
    return _call(engine.update_plan, tid, body["plan"])


@app.post("/api/tasks/{tid}/approve_plan")
def approve_plan(tid: int):
    _call(engine.approve_plan, tid)
    return get_task(tid)


@app.post("/api/tasks/{tid}/replan")
def replan(tid: int):
    engine.replan(tid)
    return {"ok": True}


@app.post("/api/tasks/{tid}/cancel")
def cancel(tid: int):
    engine.cancel_task(tid)
    return {"ok": True}


@app.post("/api/tasks/{tid}/resume")
def resume(tid: int, body: dict = Body(default={})):
    engine.resume_budget(tid, body.get("budget_usd"))
    return {"ok": True}


@app.post("/api/stages/{sid}/{action}")
def stage_action(sid: int, action: str, body: dict = Body(default={})):
    if action == "approve":
        _call(engine.approve_stage, sid)
    elif action == "edit":
        _call(engine.edit_stage, sid, body.get("text", ""))
    elif action == "redo":
        _call(engine.redo_stage, sid, body.get("notes", ""))
    else:
        bad("unknown action")
    return {"ok": True}


@app.post("/api/assignments/{aid}/{action}")
def assignment_action(aid: int, action: str, body: dict = Body(default={})):
    if not db.q1("SELECT 1 FROM assignments WHERE id=?", (aid,)):
        bad("no such work item", 404)
    if action == "approve":
        _call(engine.approve_assignment, aid)
    elif action == "edit":
        _call(engine.edit_assignment, aid, body.get("text", ""))
    elif action == "redo":
        _call(engine.redo_assignment, aid, body.get("notes", ""))
    else:
        bad("unknown action")
    return {"ok": True}


@app.get("/api/assignments/{aid}")
def get_assignment(aid: int):
    a = db.q1("SELECT * FROM assignments WHERE id=?", (aid,))
    if not a:
        bad("no such work item", 404)
    a["display"] = outputs.strip_files(a["output"] or "")
    a["files"] = json.loads(a["files_json"]) if a["files_json"] else {}
    return a


# ---------------------------------------------------------------- downloads
@app.get("/api/tasks/{tid}/download/{kind}")
def download(tid: int, kind: str):
    t = db.q1("SELECT * FROM tasks WHERE id=?", (tid,))
    if not t:
        bad("no such task", 404)
    if kind == "zip":
        return Response(outputs.task_zip(t), media_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="task-{tid}.zip"'})
    if kind == "report":
        return Response(outputs.task_markdown(t), media_type="text/markdown",
                        headers={"Content-Disposition": f'attachment; filename="task-{tid}-report.md"'})
    if kind == "posts":
        return Response(outputs.posts_csv(t["project_id"], tid), media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="task-{tid}-posts.csv"'})
    bad("unknown download")


# ---------------------------------------------------------------- approvals inbox
@app.get("/api/approvals")
def approvals():
    plans = db.q("SELECT t.id, t.text, t.status, t.status_note, t.project_id, p.name project FROM tasks t JOIN projects p ON p.id=t.project_id "
                 "WHERE t.status IN ('plan_ready','budget_paused') ORDER BY t.id")
    stages = db.q("SELECT s.id, s.sector, s.task_id, s.lead_agent_id, t.text task, t.project_id FROM stages s JOIN tasks t ON t.id=s.task_id "
                  "WHERE s.status='waiting_approval' ORDER BY s.id")
    for s in stages:
        s["sector_name"] = config.SECTOR_NAMES[s["sector"]]
    return {"plans": plans, "stages": stages, "posts": posts_for(None, only_pending=True), "counts": _counts()}


# ---------------------------------------------------------------- posts
def posts_for(pid: int | None, only_pending: bool = False) -> list[dict]:
    sql = "SELECT p.*, a.label account_label FROM posts p LEFT JOIN accounts a ON a.id=p.account_id WHERE 1=1"
    args = []
    if pid is not None:
        sql += " AND p.project_id=?"
        args.append(pid)
    if only_pending:
        sql += " AND p.status='needs_approval'"
    rows = db.q(sql + " ORDER BY p.scheduled_at, p.id", args)
    for r in rows:
        ag = agents_mod.get(r["agent_id"]) if r["agent_id"] else None
        r["agent_name"] = f"{ag['name']} ({ag['role']})" if ag else "you"
        r["full_text"] = publishing.full_text(r)
        r["has_media"] = bool(r["media_path"])
        r.pop("media_path", None)
        r["approval"] = publishing.valid_approval(db.q1("SELECT * FROM posts WHERE id=?", (r["id"],))) if r["status"] in ("approved", "published") else None
    return rows


@app.get("/api/posts")
def list_posts(project_id: int | None = None):
    return posts_for(project_id)


@app.post("/api/posts/{post_id}/{action}")
def post_action(post_id: int, action: str, body: dict = Body(default={})):
    if action == "approve":
        _call(publishing.approve, post_id, bool(body.get("publish_now")), body.get("note", ""))
    elif action == "edit":
        _call(publishing.edit, post_id, body, "client")
    elif action == "reject":
        _call(publishing.reject, post_id, body.get("notes", ""))
    elif action == "remove_media":
        _call(publishing.edit, post_id, {"media_path": None}, "client")
    elif action == "metrics":
        return _metrics(post_id)
    else:
        bad("unknown action")
    return {"ok": True}


@app.post("/api/posts/{post_id}/media")
async def upload_media(post_id: int, file: UploadFile = File(...)):
    ext = Path(file.filename or "").suffix.lower()
    if ext not in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".mp4"):
        bad("upload a PNG, JPEG, GIF, WebP or MP4 file")
    config.MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    dest = config.MEDIA_DIR / f"{uuid.uuid4().hex}{ext}"
    dest.write_bytes(await file.read())
    _call(publishing.edit, post_id, {"media_path": str(dest)}, "client")
    return {"ok": True}


@app.get("/api/posts/{post_id}/media")
def get_media(post_id: int):
    p = db.q1("SELECT media_path FROM posts WHERE id=?", (post_id,))
    if not p or not p["media_path"] or not Path(p["media_path"]).exists():
        bad("no media", 404)
    import mimetypes
    return Response(Path(p["media_path"]).read_bytes(), media_type=mimetypes.guess_type(p["media_path"])[0] or "application/octet-stream")


def _metrics(post_id: int):
    p = db.q1("SELECT * FROM posts WHERE id=?", (post_id,))
    if not p or p["status"] != "published":
        bad("only published posts have metrics")
    acc = db.q1("SELECT * FROM accounts WHERE id=?", (p["account_id"],))
    try:
        if db.get_setting("dry_run") or acc["platform"] == "fake":
            return CLIENTS["fake"].metrics(acc, None, p["live_url"])
        return CLIENTS[acc["platform"]].metrics(acc, secrets_store.load(acc["id"]), p["live_url"])
    except Exception as e:  # noqa: BLE001
        bad(f"could not read metrics: {publishing._safe_error(e)}")


@app.get("/api/publish_log")
def publish_log():
    return db.q("SELECT * FROM publish_log ORDER BY id DESC LIMIT 500")


@app.get("/fake/{post_id}", response_class=HTMLResponse)
def fake_post(post_id: int):
    import html
    p = db.q1("SELECT * FROM posts WHERE id=? AND status='published'", (post_id,))
    if not p:
        return HTMLResponse("<p>Not published.</p>", 404)
    return HTMLResponse(f"<!DOCTYPE html><title>Fake platform post {post_id}</title><body style='font-family:system-ui;max-width:560px;margin:40px auto'>"
                        f"<p style='color:#666'>Fake platform (nothing was posted to a real network)</p>"
                        f"<div style='border:1px solid #ddd;border-radius:12px;padding:16px;white-space:pre-wrap'>{html.escape(publishing.full_text(p))}</div>"
                        f"<p style='color:#666'>Published {html.escape(p['updated_at'])}</p></body>")


# ---------------------------------------------------------------- accounts
@app.get("/api/accounts")
def list_accounts():
    return db.q("SELECT id, platform, label, handle, instance_url, created_at FROM accounts ORDER BY id")


@app.post("/api/accounts")
def add_account(body: dict = Body(...)):
    platform = body.get("platform")
    if platform == "mastodon":
        url = (body.get("instance_url") or "").rstrip("/")
        if not url.startswith("https://"):
            bad("instance URL must start with https://")
        account, secret = {"instance_url": url}, {"access_token": (body.get("access_token") or "").strip()}
    elif platform == "bluesky":
        account, secret = {"handle": (body.get("handle") or "").lstrip("@").strip()}, {"app_password": (body.get("app_password") or "").strip()}
    else:
        bad("supported platforms: mastodon, bluesky")
    if not all(secret.values()):
        bad("enter the credentials")
    try:
        handle = CLIENTS[platform].verify(account, secret)
    except Exception as e:  # noqa: BLE001
        bad(f"could not sign in: {publishing._safe_error(e)}")
    label = (body.get("label") or "").strip() or f"{platform.title()} {handle}"
    aid = db.ex("INSERT INTO accounts(platform, label, handle, instance_url, created_at) VALUES (?,?,?,?,?)",
                (platform, label, account.get("handle") or handle, account.get("instance_url"), db.now_iso()))
    secrets_store.save(aid, secret)
    return {"id": aid, "label": label}


@app.delete("/api/accounts/{aid}")
def delete_account(aid: int):
    acc = db.q1("SELECT * FROM accounts WHERE id=?", (aid,))
    if not acc or acc["platform"] == "fake":
        bad("this account can't be removed")
    secrets_store.delete(aid)
    db.ex("UPDATE posts SET account_id=NULL, status='needs_approval' WHERE account_id=? AND status IN ('needs_approval','approved')", (aid,))
    db.ex("UPDATE approvals SET revoked=1 WHERE kind='post' AND ref_id IN (SELECT id FROM posts WHERE account_id IS NULL)")
    db.ex("DELETE FROM accounts WHERE id=?", (aid,))
    return {"ok": True}


# ---------------------------------------------------------------- agents
@app.get("/api/agents")
def list_agents():
    return [agents_mod.public(a) | {"load": engine.agent_load(a["id"])} for a in agents_mod.all_agents().values()]


@app.get("/api/agents/{agent_id}")
def agent_detail(agent_id: str):
    a = agents_mod.get(agent_id)
    if not a:
        bad("no such agent", 404)
    clk = engine.get_clock()
    act = sim.activity(a, clk.minutes, db.all_settings())
    jobs = db.q("SELECT a.id, a.kind, a.status, a.output_type, a.sim_progress, a.sim_required, a.updated_at, a.error, t.text task, "
                "a.task_id, a.post_id FROM assignments a LEFT JOIN tasks t ON t.id=a.task_id WHERE a.agent_id=? ORDER BY a.id DESC LIMIT 20",
                (agent_id,))
    return agents_mod.public(a) | {"activity": act["activity"], "location": sim.place_name(act.get("place")),
                                   "driving": act.get("from") and f"{sim.place_name(act['from'])} → {sim.place_name(act['to'])}",
                                   "home_name": sim.place_name(a["home"]), "office_name": sim.place_name(f"office-{a['office']}"),
                                   "load": engine.agent_load(agent_id), "jobs": jobs}


@app.put("/api/agents/{agent_id}")
def edit_agent(agent_id: str, body: dict = Body(...)):
    try:
        agents_mod.update(agent_id, body)
    except (KeyError, ValueError) as e:
        bad(str(e))
    return agent_detail(agent_id)


app.mount("/", StaticFiles(directory=config.ROOT / "static", html=True), name="static")
