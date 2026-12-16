"""Parsing agent outputs (code files, posts) and building downloadable deliverables."""

import csv
import io
import json
import re
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import PurePosixPath

from . import config, db

FILE_RE = re.compile(r"^=== FILE: (.+?) ===\n(.*?)\n=== END FILE ===", re.DOTALL | re.MULTILINE)
POSTS_RE = re.compile(r"```posts\s*\n(.*?)\n```", re.DOTALL)

FILE_FORMAT_HELP = """Output every file in full using exactly this format (one block per file, no other wrapping):

=== FILE: relative/path/to/file.ext ===
<complete file content>
=== END FILE ===

Use relative paths only. To change an existing file, output the whole new version of it."""

POSTS_FORMAT_HELP = """Put the final posts in ONE fenced block whose language tag is `posts`, containing a JSON array:

```posts
[
  {"platform": "mastodon", "text": "Post text without hashtags", "hashtags": ["#Tag1", "#Tag2"],
   "scheduled_at": "2030-01-15T14:00:00Z", "media_note": "Describe the image or video to attach, or empty"}
]
```

platform is one of: mastodon, bluesky, fake. Keep text + hashtags under 300 characters for bluesky and
500 for mastodon. scheduled_at is an ISO 8601 UTC time in the future. These are proposals only: each post
will be reviewed and approved by the client before anything is published."""


def safe_path(p: str) -> str | None:
    p = p.strip().strip("`").replace("\\", "/")
    pp = PurePosixPath(p)
    if not p or pp.is_absolute() or ".." in pp.parts or p.startswith("~"):
        return None
    return str(pp)


def parse_files(text: str) -> dict[str, str]:
    files = {}
    for path, content in FILE_RE.findall(text or ""):
        sp = safe_path(path)
        if sp:
            files[sp] = content.rstrip("\n") + "\n"
    return files


def strip_files(text: str) -> str:
    """The prose part of an output, with file bodies replaced by a short marker."""
    return FILE_RE.sub(lambda m: f"[file: {m.group(1)}]", text or "").strip()


def parse_posts(text: str) -> list[dict]:
    m = POSTS_RE.findall(text or "")
    if not m:
        return []
    try:
        items = json.loads(m[-1])
    except json.JSONDecodeError:
        return []
    out = []
    for it in items if isinstance(items, list) else []:
        if not isinstance(it, dict) or not str(it.get("text", "")).strip():
            continue
        tags = it.get("hashtags") or []
        if isinstance(tags, str):
            tags = tags.split()
        tags = [t if str(t).startswith("#") else f"#{t}" for t in tags]
        platform = str(it.get("platform", "fake")).lower()
        if platform not in ("mastodon", "bluesky", "fake"):
            platform = "fake"
        out.append({"platform": platform, "text": str(it["text"]).strip(), "hashtags": " ".join(tags),
                    "scheduled_at": normalise_time(it.get("scheduled_at")),
                    "media_note": str(it.get("media_note", "") or "")})
    return out


def normalise_time(value) -> str | None:
    """Parse to an ISO UTC string; past or invalid times become tomorrow 15:00 UTC."""
    now = datetime.now(timezone.utc)
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        if dt > now:
            return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat()
    except (TypeError, ValueError):
        pass
    t = (now + timedelta(days=1)).replace(hour=15, minute=0, second=0, microsecond=0)
    return t.isoformat()


# ---------------------------------------------------------------- disk + downloads
def task_dir(project_id: int, task_id: int):
    d = config.PROJECTS_DIR / f"project-{project_id}" / f"task-{task_id}"
    d.mkdir(parents=True, exist_ok=True)
    return d


def write_code(project_id: int, task_id: int, files: dict[str, str]):
    root = task_dir(project_id, task_id) / "code"
    for rel, content in files.items():
        target = (root / rel).resolve()
        if not str(target).startswith(str(root.resolve())):
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")


def code_files(project_id: int, task_id: int) -> dict[str, str]:
    root = task_dir(project_id, task_id) / "code"
    if not root.exists():
        return {}
    return {str(p.relative_to(root)): p.read_text(encoding="utf-8", errors="replace")
            for p in sorted(root.rglob("*")) if p.is_file()}


def posts_csv(project_id: int, task_id: int | None = None) -> str:
    rows = db.q("SELECT p.*, a.label AS account_label FROM posts p LEFT JOIN accounts a ON a.id=p.account_id "
                "WHERE p.project_id=?" + (" AND p.task_id=?" if task_id else "") + " ORDER BY p.scheduled_at",
                (project_id, task_id) if task_id else (project_id,))
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["date", "platform", "account", "caption", "hashtags", "media_note", "approval_status", "live_url"])
    for r in rows:
        w.writerow([r["scheduled_at"] or "", r["platform"], r["account_label"] or "", r["text"], r["hashtags"],
                    r["media_note"] or "", r["status"], r["live_url"] or ""])
    return buf.getvalue()


def task_markdown(task: dict) -> str:
    """The final combined report, or the approved sector deliverables so far."""
    if task.get("final_report"):
        return task["final_report"]
    stages = db.q("SELECT * FROM stages WHERE task_id=? ORDER BY idx", (task["id"],))
    parts = [f"# {task['text']}\n\n_Work in progress: approved sector deliverables so far._\n"]
    for s in stages:
        if s["status"] == "done" and s["combined_output"]:
            parts.append(f"\n## {config.SECTOR_NAMES.get(s['sector'], s['sector'])}\n\n{strip_files(s['combined_output'])}\n")
    return "\n".join(parts)


def task_zip(task: dict) -> bytes:
    buf = io.BytesIO()
    pid, tid = task["project_id"], task["id"]
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        base = f"task-{tid}"
        for rel, content in code_files(pid, tid).items():
            z.writestr(f"{base}/code/{rel}", content)
        z.writestr(f"{base}/REPORT.md", task_markdown(task))
        for s in db.q("SELECT * FROM stages WHERE task_id=? AND status='done' ORDER BY idx", (tid,)):
            name = config.SECTOR_NAMES.get(s["sector"], s["sector"]).lower().replace(" ", "-")
            z.writestr(f"{base}/sectors/{s['idx'] + 1:02d}-{name}.md", strip_files(s["combined_output"] or ""))
        if db.q1("SELECT 1 FROM posts WHERE task_id=?", (tid,)):
            z.writestr(f"{base}/posts.csv", posts_csv(pid, tid))
    return buf.getvalue()
