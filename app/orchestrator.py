"""The orchestrator: plans tasks, estimates cost, and builds the prompt for every job."""

import json
import re
from datetime import datetime, timedelta, timezone

from . import agents as agents_mod
from . import config, db, llm, outputs

COMMON_RULES = """Rules for all your work:
- Do the real work. Produce complete, specific, usable output for this client, never placeholders or "TBD".
- Write in English unless the client's task says otherwise.
- Never invent sources, statistics, quotes, people or URLs. If you have no web search results, say that findings
  come from your own knowledge (with its cutoff) and mark estimates as estimates with their assumptions.
- When something is unclear, make a reasonable assumption, state it under "Assumptions", and continue.
- Nothing you write is published or sent anywhere. Any social posts you propose go to the client's approval queue.
- Use Markdown with clear headings. Be thorough but not padded."""

PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "task_type": {"type": "string", "enum": ["build", "research", "growth", "other"]},
        "title": {"type": "string"},
        "summary": {"type": "string"},
        "deliverables": {"type": "array", "items": {"type": "string"}},
        "will_propose_posts": {"type": "boolean"},
        "sectors": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "sector": {"type": "string", "enum": config.SECTOR_IDS},
                    "goal": {"type": "string"},
                    "assignments": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "agent_id": {"type": "string"},
                                "step": {"type": "integer"},
                                "instructions": {"type": "string"},
                                "output_type": {"type": "string", "enum": ["document", "code", "posts"]},
                            },
                            "required": ["agent_id", "step", "instructions", "output_type"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["sector", "goal", "assignments"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["task_type", "title", "summary", "deliverables", "will_propose_posts", "sectors"],
    "additionalProperties": False,
}

PLANNING_GUIDE = """How to plan:
- Pick ONLY the sectors this task needs, in the order they should work. Sectors work strictly one after another;
  each receives the approved outputs of the sectors before it. Use as few agents as do the job well.
- Within a sector, give each chosen agent a `step` number. Agents with the same step work in parallel; a higher
  step starts after lower steps finish and sees their outputs. Use steps when one agent's work depends on another's.
- The sector lead (marked LEAD) merges the team's outputs into the sector deliverable automatically, so you do not
  need a separate "combine" assignment. Include the lead as a worker only if their own role is needed.
- output_type: "code" for agents that write project files, "posts" for agents that write ready-to-post social
  posts, otherwise "document".
- Instructions must be specific to this task: what to produce, the format, and what "good" looks like.

Typical shapes (adapt to the task, do not copy blindly):
- Build an app or website: Product (requirements, user stories) -> Design (flows, screens, visual system) ->
  Engineering (frontend and backend/mobile write code in step 1, QA writes tests in step 2; all output_type code)
  -> Security (review the code; the AppSec lead may output fixed files as code). Mobile apps: one cross-platform
  project (Expo/React Native or a mobile-friendly web app) unless the task says otherwise. The code must run
  locally from the README with as few dependencies as possible.
- Research: AI Specialists (research, data analysis) -> optionally Product or Finance or Marketing for
  recommendations. Deliverable: a structured report with findings, comparisons, recommendations and sources.
- Grow social media: Marketing (positioning, audience, goals) -> Social Media (strategy and content calendar by
  the lead, posts by the content creator with output_type posts, metrics by the analytics specialist).
  will_propose_posts = true.
- Anything else: choose the most relevant sectors and output formats."""


def roster_text() -> str:
    lines = []
    for sid, name, _ in config.SECTORS:
        lines.append(f"\n{name} (sector id: {sid})")
        for a in agents_mod.sector_members(sid):
            lead = " LEAD" if a["is_lead"] else ""
            lines.append(f"  - {a['id']}: {a['name']}, {a['role']}{lead}. {a['system_prompt']}")
    return "\n".join(lines)


def project_context(project_id: int, exclude_task_id: int | None, include_code: bool) -> str:
    """Earlier approved work in the same project, for follow-up tasks."""
    tasks = db.q("SELECT * FROM tasks WHERE project_id=? AND id!=? AND status IN ('completed','running','budget_paused') ORDER BY id",
                 (project_id, exclude_task_id or -1))
    parts = []
    for t in tasks:
        stages = db.q("SELECT * FROM stages WHERE task_id=? AND status='done' ORDER BY idx", (t["id"],))
        if not stages:
            continue
        parts.append(f"\n### Earlier task: {t['text']}")
        for s in stages:
            parts.append(f"\n#### Approved {config.SECTOR_NAMES[s['sector']]} deliverable\n{outputs.strip_files(s['combined_output'] or '')}")
        files = outputs.code_files(project_id, t["id"])
        if files:
            parts.append(code_block(files, include_code, f"Code from earlier task {t['id']}"))
    if not parts:
        return ""
    return "## Earlier approved work in this project\n" + "\n".join(parts)


def code_block(files: dict[str, str], include_content: bool, title: str) -> str:
    total = sum(len(c) for c in files.values())
    if include_content and total < 600_000:
        body = "\n".join(f"=== FILE: {p} ===\n{c.rstrip()}\n=== END FILE ===" for p, c in files.items())
    else:
        body = "Files: " + ", ".join(files) + ("" if include_content else "")
        if include_content:
            body += f"\n(Contents omitted: {total} characters is too large to include.)"
    return f"\n#### {title}\n{body}"


# ---------------------------------------------------------------- planning
def plan(task: dict, settings: dict) -> tuple[dict, float]:
    """Returns (plan, cost). Never starts work: the plan waits for the client's approval."""
    if settings["dry_run"]:
        return dry_plan(task["text"]), 0.0
    ctx = project_context(task["project_id"], task["id"], include_code=False)
    user = f"""Client task: {task['text']}

{ctx}

Agency roster (agent ids, roles):
{roster_text()}

{PLANNING_GUIDE}

Today's date: {datetime.now(timezone.utc).date().isoformat()}. Produce the plan."""
    system = agents_mod.get("orchestrator")["system_prompt"] + "\n\n" + COMMON_RULES
    r = llm.call(settings["model_lead"], system, user, effort=settings["effort_lead"], max_tokens=16000,
                 json_schema=PLAN_SCHEMA)
    llm.record_usage(task["project_id"], task["id"], None, r)
    return clean_plan(json.loads(r.text)), r.cost_usd


def clean_plan(p: dict) -> dict:
    """Drop unknown agents and empty sectors; keep sector order as given."""
    sectors, seen = [], set()
    for s in p.get("sectors", []):
        sid = s.get("sector")
        if sid not in config.SECTOR_IDS or sid in seen:
            continue
        members = {a["id"] for a in agents_mod.sector_members(sid)}
        asg, used = [], set()
        for a in s.get("assignments", []):
            if a.get("agent_id") in members and a["agent_id"] not in used:
                used.add(a["agent_id"])
                asg.append({"agent_id": a["agent_id"], "step": max(1, int(a.get("step", 1))),
                            "instructions": str(a.get("instructions", "")).strip(),
                            "output_type": a.get("output_type") if a.get("output_type") in ("document", "code", "posts") else "document"})
        if asg:
            seen.add(sid)
            sectors.append({"sector": sid, "goal": str(s.get("goal", "")).strip(), "assignments": asg})
    p["sectors"] = sectors
    p["will_propose_posts"] = any(a["output_type"] == "posts" for s in sectors for a in s["assignments"])
    p.setdefault("deliverables", [])
    p.setdefault("title", "")
    p.setdefault("summary", "")
    if p.get("task_type") not in ("build", "research", "growth", "other"):
        p["task_type"] = "other"
    return p


def classify(text: str) -> str:
    t = text.lower()
    if re.search(r"\b(build|code|develop|create (an? )?(app|website|site|tool)|web app|mobile app|program)\b", t):
        return "build"
    if re.search(r"\b(social|instagram|twitter|tiktok|followers|grow|mastodon|bluesky|posts?)\b", t):
        return "growth"
    if re.search(r"\b(research|market|analy[sz]e|study|investigate|compare|report)\b", t):
        return "research"
    return "other"


def dry_plan(text: str) -> dict:
    kind = classify(text)
    A = lambda aid, step, ins, ot="document": {"agent_id": aid, "step": step, "instructions": ins, "output_type": ot}
    if kind == "build":
        sectors = [
            {"sector": "product", "goal": "Define the MVP: users, features, user stories with acceptance criteria.",
             "assignments": [A("prod_pm", 1, "Write the product requirements: problem, users, MVP features, success metrics."),
                             A("prod_owner", 1, "Write user stories with acceptance criteria for the MVP.")]},
            {"sector": "design", "goal": "Design the flows, screens and visual system.",
             "assignments": [A("des_lead", 1, "Design user flows and describe each screen."),
                             A("des_ui", 1, "Define the visual system with colours, type and components.")]},
            {"sector": "engineering", "goal": "Build a runnable project with README and tests.",
             "assignments": [A("eng_frontend", 1, "Build the web frontend.", "code"),
                             A("eng_backend", 1, "Build the data layer and app logic.", "code"),
                             A("eng_qa", 2, "Write automated tests and run scripts.", "code")]},
            {"sector": "security", "goal": "Review the code for security and privacy issues.",
             "assignments": [A("sec_appsec", 1, "Review the code and list prioritised fixes.")]},
        ]
        deliverables = ["Runnable code project (zip) with README and tests", "Product and design specs", "Security review"]
    elif kind == "growth":
        sectors = [
            {"sector": "marketing", "goal": "Positioning, audience and growth goals.",
             "assignments": [A("mkt_strategy", 1, "Define audience, positioning, goals and KPIs.")]},
            {"sector": "social", "goal": "Strategy, content calendar, ready-to-post posts and metrics.",
             "assignments": [A("soc_content", 1, "Write ready-to-post posts for the first two weeks.", "posts"),
                             A("soc_analytics", 1, "Define metrics, targets and experiments."),
                             A("soc_community", 1, "Write the community strategy and content calendar.")]},
        ]
        deliverables = ["Growth strategy (Markdown)", "Content calendar", "Posts in the approval queue + CSV", "Metrics to track"]
    else:
        sectors = [
            {"sector": "ai", "goal": "Research the topic and analyse the data.",
             "assignments": [A("ai_research", 1, "Research the topic and summarise findings with sources policy."),
                             A("ai_data", 1, "Size the market and build comparison tables.")]},
            {"sector": "product", "goal": "Turn findings into recommendations.",
             "assignments": [A("prod_analyst", 1, "Recommend opportunities and next steps based on the research.")]},
        ]
        deliverables = ["Structured research report (Markdown) with recommendations"]
    return clean_plan({"task_type": kind if kind != "other" else "research", "title": text[:80],
                       "summary": f"[Dry run] A {kind} plan using {len(sectors)} sectors.",
                       "deliverables": deliverables, "will_propose_posts": kind == "growth", "sectors": sectors})


# ---------------------------------------------------------------- cost estimate
OUT_TOKENS = {"document": 6000, "posts": 6000, "code": 30000}
SIM_MINUTES = {"document": 120, "posts": 120, "code": 240, "combine": 90, "post_revision": 30}


def model_for(agent: dict, output_type: str, kind: str, settings: dict) -> tuple[str, str]:
    if agent["id"] == "orchestrator" or agent["is_lead"] or output_type == "code" or kind == "combine":
        return settings["model_lead"], settings["effort_lead"]
    return settings["model_specialist"], settings["effort_specialist"]


def estimate(p: dict, settings: dict) -> dict:
    """Rough cost: context grows as sectors hand off. Thinking tokens are folded into an output multiplier."""
    total, rows, context = 0.0, [], 4000
    for s in p["sectors"]:
        sector_out = 0
        for a in s["assignments"]:
            ag = agents_mod.get(a["agent_id"])
            model, _ = model_for(ag, a["output_type"], "work", settings)
            out = OUT_TOKENS[a["output_type"]]
            pin, pout = config.price_for(model)
            c = context / 1e6 * pin + out * 1.6 / 1e6 * pout
            if settings.get("web_search") and s["sector"] in ("ai", "product", "marketing"):
                c += 5 * config.WEB_SEARCH_PRICE
            total += c
            sector_out += out
        if len(s["assignments"]) > 1:
            lead = agents_mod.sector_lead(s["sector"])
            model, _ = model_for(lead, "document", "combine", settings)
            pin, pout = config.price_for(model)
            code = any(a["output_type"] == "code" for a in s["assignments"])
            out = 20000 if code else 7000
            total += (context + sector_out) / 1e6 * pin + out * 1.6 / 1e6 * pout
        rows.append({"sector": s["sector"], "agents": len(s["assignments"])})
        context += min(sector_out, 40000)
    total += 0.15  # final summary
    return {"usd": round(total, 2), "low": round(total * 0.6, 2), "high": round(total * 1.8, 2),
            "dry_run": bool(settings["dry_run"])}


# ---------------------------------------------------------------- job prompts
def stage_code_tree(task: dict, stage: dict | None, upto_assignment_id: int | None = None) -> dict[str, str]:
    """Approved code on disk for this task, plus files from finished assignments in the current stage."""
    files = outputs.code_files(task["project_id"], task["id"])
    if stage:
        for a in db.q("SELECT * FROM assignments WHERE stage_id=? AND kind='work' AND status IN ('done','approved') "
                      "AND files_json IS NOT NULL ORDER BY step, id", (stage["id"],)):
            if upto_assignment_id and a["id"] == upto_assignment_id:
                continue
            files.update(json.loads(a["files_json"]))
    return files


def job_prompt(job: dict, settings: dict) -> tuple[str, str]:
    agent = agents_mod.get(job["agent_id"])
    system = f"You are {agent['name']}, {agent['role']} at an AI agency.\n{agent['system_prompt']}\n\n{COMMON_RULES}"
    if job["kind"] == "post_revision":
        post = db.q1("SELECT * FROM posts WHERE id=?", (job["post_id"],))
        user = f"""The client rejected this proposed {post['platform']} post and asked for a revision.

Current post:
Text: {post['text']}
Hashtags: {post['hashtags']}
Proposed time (UTC): {post['scheduled_at']}
Media note: {post['media_note'] or '(none)'}

Client's notes: {job['notes'] or '(none)'}

Revise the post to address the notes. Output ONLY the revised post using the format below (a list with one item).

{outputs.POSTS_FORMAT_HELP}"""
        return system, user

    task = db.q1("SELECT * FROM tasks WHERE id=?", (job["task_id"],))
    stage = db.q1("SELECT * FROM stages WHERE id=?", (job["stage_id"],))
    p = json.loads(task["plan_json"])
    sector_name = config.SECTOR_NAMES[stage["sector"]]
    is_code = job["output_type"] == "code" or (job["kind"] == "combine" and any(
        a["output_type"] == "code" for a in db.q("SELECT output_type FROM assignments WHERE stage_id=? AND kind='work'", (stage["id"],))))
    needs_code = is_code or stage["sector"] == "security"

    parts = [f"# Client task\n{task['text']}",
             f"# Agreed plan\nType: {p['task_type']}. {p.get('summary', '')}\nFinal deliverables: " + "; ".join(p.get("deliverables", [])),
             "Sector order: " + " -> ".join(config.SECTOR_NAMES[s['sector']] for s in p["sectors"])]
    ctx = project_context(task["project_id"], task["id"], include_code=needs_code)
    if ctx:
        parts.append(ctx)
    prev = db.q("SELECT * FROM stages WHERE task_id=? AND idx<? AND status='done' ORDER BY idx", (task["id"], stage["idx"]))
    if prev:
        parts.append("# Approved deliverables from earlier sectors (your inputs)")
        for s in prev:
            parts.append(f"## {config.SECTOR_NAMES[s['sector']]}\n{outputs.strip_files(s['combined_output'] or '')}")
    files = stage_code_tree(task, stage, job["id"] if job["kind"] == "work" else None)
    if files and needs_code:
        parts.append("# Current project files" + code_block(files, True, "Project files so far"))

    if job["kind"] == "work":
        mates = db.q("SELECT * FROM assignments WHERE stage_id=? AND kind='work' AND step<? AND status IN ('done','approved') ORDER BY step, id",
                     (stage["id"], job["step"]))
        if mates:
            parts.append("# Your teammates' finished work in this sector")
            for m in mates:
                ma = agents_mod.get(m["agent_id"])
                parts.append(f"## {ma['name']} ({ma['role']})\n{outputs.strip_files(m['output'] or '')}")
        parts.append(f"# Your assignment ({sector_name} sector)\nSector goal: {stage['goal']}\n\n{job['instructions']}")
    else:
        members = db.q("SELECT * FROM assignments WHERE stage_id=? AND kind='work' ORDER BY step, id", (stage["id"],))
        parts.append(f"# Your team's outputs ({sector_name})")
        for m in members:
            ma = agents_mod.get(m["agent_id"])
            parts.append(f"## {ma['name']} ({ma['role']})\n{outputs.strip_files(m['output'] or '')}")
        parts.append(f"""# Your assignment as {sector_name} lead
Sector goal: {stage['goal']}

Combine your team's work into ONE complete sector deliverable for the client and the next sector. Resolve
contradictions, remove duplication, fill gaps with your own expertise, and keep every useful specific.
Start with a short summary of what this sector delivers.""")
        if is_code:
            parts.append("""You are integrating the code. Make sure the project runs from a clean checkout: consistent file
names and imports, a dependency manifest if needed, and a README.md with exact setup, run and test commands.
Output only files you add or change (each in full); files you do not output are kept as they are.""")

    if job["output_type"] == "code" or (job["kind"] == "combine" and is_code):
        parts.append("# Output format\nFirst a short explanation (what you built, how to run it), then the files.\n" + outputs.FILE_FORMAT_HELP)
    if job["output_type"] == "posts" or (job["kind"] == "combine" and any(
            a["output_type"] == "posts" for a in db.q("SELECT output_type FROM assignments WHERE stage_id=? AND kind='work'", (stage["id"],)))):
        parts.append(f"# Posts\nToday is {datetime.now(timezone.utc).date().isoformat()} (UTC).\n{outputs.POSTS_FORMAT_HELP}"
                     + ("\nAs lead, include the final, complete list of posts (revised as needed) in your posts block." if job["kind"] == "combine" else ""))
    if job["notes"]:
        parts.append(f"# Redo requested by the client\nPrevious version:\n{outputs.strip_files(job['output'] or '')[:20000]}\n\n"
                     f"Client's notes: {job['notes']}\nProduce a complete new version that addresses the notes.")
    return system, "\n\n".join(parts)


# ---------------------------------------------------------------- dry-run outputs
def dry_output(job: dict) -> str:
    agent = agents_mod.get(job["agent_id"])
    if job["kind"] == "post_revision":
        post = db.q1("SELECT * FROM posts WHERE id=?", (job["post_id"],))
        rev = {"platform": post["platform"], "text": f"{post['text']} (revised: {job['notes'] or 'tightened'})",
               "hashtags": post["hashtags"].split(), "scheduled_at": post["scheduled_at"], "media_note": post["media_note"] or ""}
        return "```posts\n" + json.dumps([rev]) + "\n```"
    task = db.q1("SELECT * FROM tasks WHERE id=?", (job["task_id"],))
    note = f"\n\n_Redo notes addressed: {job['notes']}_" if job["notes"] else ""
    head = (f"## [Dry run] {agent['name']}, {agent['role']}\n\nSimulated output for: **{task['text']}**. "
            "No Claude API call was made. In a real run this section contains the agent's full work.\n")
    if job["kind"] == "combine":
        head = (f"# [Dry run] {config.SECTOR_NAMES[agent['sector']]} sector deliverable\n\n"
                f"Combined by {agent['name']} from the team's outputs.\n\n### Summary\n- Key point one\n- Key point two\n")
    body = head + "\n### Findings\n- Example finding with a stated assumption.\n\n### Recommendations\n1. First recommendation.\n2. Second recommendation.\n" + note
    if job["output_type"] == "code" and job["kind"] == "work":
        body += "\n" + "\n".join(f"=== FILE: {p} ===\n{c}\n=== END FILE ===" for p, c in DRY_CODE.get(agent["id"], {}).items())
    if job["output_type"] == "posts" or (job["kind"] == "combine" and db.q1(
            "SELECT 1 FROM assignments WHERE stage_id=? AND output_type='posts'", (job["stage_id"],))):
        now = datetime.now(timezone.utc)
        posts = [{"platform": "fake", "text": t, "hashtags": ["#BibleApp", "#DailyVerse"],
                  "scheduled_at": (now + timedelta(minutes=5 + 60 * i)).replace(microsecond=0).isoformat(),
                  "media_note": "Photo of an open Bible in morning light"} for i, t in enumerate([
                      "Start your day with one verse and one minute of reflection.",
                      "What verse carried you through this week? Share it below.",
                      "New: save your favourite verses and revisit them any time."])]
        body += "\n### Proposed posts\n```posts\n" + json.dumps(posts, indent=1) + "\n```\n"
    return body


DRY_CODE = {
    "eng_frontend": {
        "index.html": """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Verse of the Day</title><link rel="stylesheet" href="style.css"></head>
<body><main><h1>Verse of the Day</h1><blockquote id="verse"></blockquote><p id="ref"></p>
<button id="next">Another verse</button></main><script src="app.js"></script></body></html>""",
        "style.css": "body{font-family:system-ui,sans-serif;max-width:640px;margin:40px auto;padding:0 16px}blockquote{font-size:1.3em}",
    },
    "eng_backend": {
        "verses.json": json.dumps([{"ref": "Psalm 23:1", "text": "The Lord is my shepherd; I shall not want."},
                                   {"ref": "John 1:5", "text": "And the light shineth in darkness; and the darkness comprehended it not."},
                                   {"ref": "Philippians 4:13", "text": "I can do all things through Christ which strengtheneth me."}], indent=1),
        "app.js": """fetch('verses.json').then(r => r.json()).then(vs => {
  let i = new Date().getDate() % vs.length;
  const show = () => { document.getElementById('verse').textContent = vs[i].text; document.getElementById('ref').textContent = vs[i].ref; };
  document.getElementById('next').onclick = () => { i = (i + 1) % vs.length; show(); };
  show();
});""",
        "README.md": "# Verse of the Day (dry-run sample)\n\nRun: `python3 -m http.server 8000` in this folder, then open http://localhost:8000\n\nTest: `python3 -m unittest discover tests`\n",
    },
    "eng_qa": {
        "tests/test_verses.py": """import json, pathlib, unittest

class TestVerses(unittest.TestCase):
    def test_verses_are_valid(self):
        data = json.loads((pathlib.Path(__file__).parent.parent / 'verses.json').read_text())
        self.assertGreater(len(data), 0)
        for v in data:
            self.assertTrue(v['ref'] and v['text'])

if __name__ == '__main__':
    unittest.main()
""",
    },
}


# ---------------------------------------------------------------- final report
def final_report(task: dict, settings: dict) -> tuple[str, float]:
    stages = db.q("SELECT * FROM stages WHERE task_id=? ORDER BY idx", (task["id"],))
    p = json.loads(task["plan_json"])
    body = "\n\n".join(f"## {config.SECTOR_NAMES[s['sector']]}\n\n{outputs.strip_files(s['combined_output'] or '')}" for s in stages)
    files = outputs.code_files(task["project_id"], task["id"])
    posts = db.q("SELECT status, COUNT(*) n FROM posts WHERE task_id=? GROUP BY status", (task["id"],))
    facts = []
    if files:
        facts.append(f"Code project: {len(files)} files (download the zip; see code/README.md).")
    if posts:
        facts.append("Posts proposed: " + ", ".join(f"{r['n']} {r['status'].replace('_', ' ')}" for r in posts)
                     + ". Every post still needs your approval in the post queue before it can publish.")
    cost = 0.0
    if settings["dry_run"]:
        summary = "_[Dry run] Executive summary would be written by the orchestrator here._"
    else:
        system = agents_mod.get("orchestrator")["system_prompt"] + "\n\n" + COMMON_RULES
        user = (f"Client task: {task['text']}\nPlanned deliverables: {'; '.join(p.get('deliverables', []))}\n"
                f"{' '.join(facts)}\n\nApproved sector deliverables:\n\n{body}\n\n"
                "Write the executive summary that opens the final report: what was delivered, the key findings or "
                "decisions, how to use the deliverables, open risks, and recommended next steps. Under 600 words.")
        r = llm.call(settings["model_lead"], system, user, effort="medium", max_tokens=8000)
        llm.record_usage(task["project_id"], task["id"], None, r)
        summary, cost = r.text, r.cost_usd
    report = (f"# Final report: {task['text']}\n\n{summary}\n\n" + ("\n".join(f"- {f}" for f in facts) + "\n\n" if facts else "")
              + "---\n\n" + body + "\n")
    return report, cost
