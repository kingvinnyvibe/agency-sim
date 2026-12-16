"""The post queue and publishing.

THE APPROVAL RULE (enforced here, in the backend, not only in the UI):
Nothing leaves the app unless the client explicitly approved that exact item. publish() refuses a post when
  - publishing is paused, or
  - the post's status is not "approved", or
  - there is no un-revoked approval record whose content hash matches the post's current content
    (platform, account, text, hashtags, media and scheduled time), or
  - its approved scheduled time has not arrived yet.
Any edit to a post, by the client or by an agent, puts it back to "needs_approval" and revokes its approvals.
Sector or plan approvals and "run all automatically" never approve posts. Failures are logged, never retried
silently: a failed post needs a new explicit approval to be tried again.
"""

import hashlib
import json
import logging
from datetime import datetime, timezone

from . import db, secrets_store
from .platforms import CLIENTS, LIMITS

log = logging.getLogger("agency.publishing")

CONTENT_FIELDS = ("platform", "account_id", "text", "hashtags", "media_path", "scheduled_at")


class Refused(Exception):
    """publish() or approve() refused to act. The message says why."""


def _media_digest(path: str | None) -> str:
    if not path:
        return ""
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return "missing"


def content_hash(post: dict) -> str:
    payload = {k: post.get(k) for k in CONTENT_FIELDS}
    payload["media_sha"] = _media_digest(post.get("media_path"))
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


def full_text(post: dict) -> str:
    tags = (post.get("hashtags") or "").strip()
    text = post["text"].strip()
    if tags and tags not in text:
        return f"{text}\n\n{tags}"
    return text


def default_account(platform: str) -> int | None:
    row = db.q1("SELECT id FROM accounts WHERE platform=? ORDER BY id LIMIT 1", (platform,))
    return row["id"] if row else None


def get(post_id: int) -> dict:
    p = db.q1("SELECT * FROM posts WHERE id=?", (post_id,))
    if not p:
        raise Refused(f"post {post_id} does not exist")
    return p


# ---------------------------------------------------------------- queue operations
def create(project_id: int, task_id: int | None, agent_id: str | None, item: dict) -> int:
    now = db.now_iso()
    return db.ex("INSERT INTO posts(project_id, task_id, agent_id, platform, account_id, text, hashtags, media_note, scheduled_at,"
                 " status, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?, 'needs_approval', ?, ?)",
                 (project_id, task_id, agent_id, item["platform"], default_account(item["platform"]), item["text"],
                  item.get("hashtags", ""), item.get("media_note", ""), item.get("scheduled_at"), now, now))


def edit(post_id: int, changes: dict, by: str = "client") -> dict:
    """Edit content or schedule. Always returns the post to needs_approval and revokes earlier approvals."""
    allowed = {k: v for k, v in changes.items() if k in CONTENT_FIELDS + ("media_note",)}
    if "platform" in allowed and allowed["platform"] not in CLIENTS:
        raise Refused("unknown platform")
    if "account_id" in allowed and allowed["account_id"] is not None:
        acc = db.q1("SELECT * FROM accounts WHERE id=?", (allowed["account_id"],))
        if not acc:
            raise Refused("unknown account")
        allowed["platform"] = acc["platform"]
    with db.tx() as c:
        p = c.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone()
        if not p:
            raise Refused(f"post {post_id} does not exist")
        if p["status"] in ("publishing", "published"):
            raise Refused("a published post cannot be edited")
        sets = ", ".join(f"{k}=?" for k in allowed)
        c.execute(f"UPDATE posts SET {sets + ', ' if sets else ''}status='needs_approval', notes=?, updated_at=? WHERE id=?",
                  (*allowed.values(), f"edited by {by}", db.now_iso(), post_id))
        c.execute("UPDATE approvals SET revoked=1 WHERE kind='post' AND ref_id=?", (post_id,))
    return get(post_id)


def approve(post_id: int, publish_now: bool = False, note: str = "") -> dict:
    """The client's explicit approval of this exact post. Records the content hash that was approved."""
    with db.tx() as c:
        p = c.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone()
        if not p:
            raise Refused(f"post {post_id} does not exist")
        p = dict(p)
        if p["status"] not in ("needs_approval", "failed"):
            raise Refused(f"post is '{p['status']}', not waiting for approval")
        if not p["account_id"]:
            raise Refused(f"no {p['platform']} account is connected: choose an account first")
        if len(full_text(p)) > LIMITS.get(p["platform"], 500):
            raise Refused(f"text is {len(full_text(p))} characters; {p['platform']} allows {LIMITS[p['platform']]}")
        if publish_now:
            p["scheduled_at"] = db.now_iso()
        h = content_hash(p)
        c.execute("UPDATE approvals SET revoked=1 WHERE kind='post' AND ref_id=?", (post_id,))
        c.execute("INSERT INTO approvals(kind, ref_id, content_hash, note, approved_at) VALUES ('post', ?, ?, ?, ?)",
                  (post_id, h, note or ("approved: publish now" if publish_now else "approved for scheduled time"), db.now_iso()))
        c.execute("UPDATE posts SET status='approved', scheduled_at=?, error=NULL, updated_at=? WHERE id=?",
                  (p["scheduled_at"], db.now_iso(), post_id))
    return get(post_id)


def reject(post_id: int, notes: str = "") -> dict:
    """Reject. With notes, the creating agent revises it (the revision needs approval again)."""
    with db.tx() as c:
        p = c.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone()
        if not p:
            raise Refused(f"post {post_id} does not exist")
        if p["status"] in ("publishing", "published"):
            raise Refused("this post was already published")
        status = "revising" if notes.strip() and p["agent_id"] else "rejected"
        c.execute("UPDATE posts SET status=?, notes=?, updated_at=? WHERE id=?", (status, notes, db.now_iso(), post_id))
        c.execute("UPDATE approvals SET revoked=1 WHERE kind='post' AND ref_id=?", (post_id,))
        if status == "revising":
            c.execute("INSERT INTO assignments(project_id, task_id, post_id, agent_id, kind, instructions, output_type, status,"
                      " notes, sim_required, updated_at) VALUES (?,?,?,?, 'post_revision', 'Revise the rejected post', 'posts', 'queued', ?, 30, ?)",
                      (p["project_id"], p["task_id"], post_id, p["agent_id"], notes, db.now_iso()))
    return get(post_id)


def apply_revision(post_id: int, item: dict, agent_id: str):
    """An agent's revision. It is an edit, so it goes back to needs_approval."""
    p = get(post_id)
    if p["status"] != "revising":
        return
    edit(post_id, {"text": item["text"], "hashtags": item.get("hashtags", ""), "media_note": item.get("media_note", ""),
                   "scheduled_at": item.get("scheduled_at") or p["scheduled_at"]}, by=f"agent {agent_id}")


# ---------------------------------------------------------------- publishing
def valid_approval(post: dict) -> dict | None:
    return db.q1("SELECT * FROM approvals WHERE kind='post' AND ref_id=? AND revoked=0 AND content_hash=? "
                 "ORDER BY id DESC LIMIT 1", (post["id"], content_hash(post)))


def _due(post: dict) -> bool:
    if not post["scheduled_at"]:
        return True
    when = datetime.fromisoformat(post["scheduled_at"].replace("Z", "+00:00"))
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when <= datetime.now(timezone.utc)


def publish(post_id: int) -> dict:
    """Publish one post. Refuses (raises Refused) unless every condition of the approval rule holds."""
    if db.get_setting("publishing_paused"):
        raise Refused("publishing is paused")
    with db.tx() as c:
        row = c.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone()
        if not row:
            raise Refused(f"post {post_id} does not exist")
        post = dict(row)
        if post["status"] != "approved":
            raise Refused(f"post is '{post['status']}', not approved")
        approval = c.execute("SELECT * FROM approvals WHERE kind='post' AND ref_id=? AND revoked=0 AND content_hash=? "
                             "ORDER BY id DESC LIMIT 1", (post_id, content_hash(post))).fetchone()
        if not approval:
            raise Refused("no approval matches this post's current content")
        if not _due(post):
            raise Refused(f"not due until {post['scheduled_at']}")
        account = c.execute("SELECT * FROM accounts WHERE id=?", (post["account_id"],)).fetchone()
        if not account:
            raise Refused("the post's account is not connected")
        # Claim it atomically so it can never be published twice.
        c.execute("UPDATE posts SET status='publishing', updated_at=? WHERE id=? AND status='approved'", (db.now_iso(), post_id))
        approval, account = dict(approval), dict(account)

    dry = bool(db.get_setting("dry_run"))
    status, url, error = "published", None, None
    try:
        if dry or account["platform"] == "fake":
            url = CLIENTS["fake"].publish(account, None, full_text(post), post["media_path"], post_id)
        else:
            secret = secrets_store.load(account["id"])
            if not secret:
                raise RuntimeError("credentials for this account are missing; reconnect it in Settings")
            url = CLIENTS[account["platform"]].publish(account, secret, full_text(post), post["media_path"], post_id)
    except Exception as e:  # noqa: BLE001  record any failure, never retry silently
        status, error = "failed", _safe_error(e)
        log.warning("post %s failed to publish: %s", post_id, error)

    with db.tx() as c:
        c.execute("UPDATE posts SET status=?, live_url=?, error=?, updated_at=? WHERE id=?",
                  (status, url, error, db.now_iso(), post_id))
        c.execute("INSERT INTO publish_log(post_id, project_id, platform, account_label, attempted_at, status, url, error,"
                  " approval_id, approved_at, dry_run, text_snapshot) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                  (post_id, post["project_id"], post["platform"], account["label"], db.now_iso(), status, url, error,
                   approval["id"], approval["approved_at"], int(dry), full_text(post)))
    return get(post_id)


def _safe_error(e: Exception) -> str:
    msg = str(e)
    resp = getattr(e, "response", None)
    if resp is not None:
        try:
            msg = f"HTTP {resp.status_code}: {resp.text[:300]}"
        except Exception:
            pass
    return msg[:500]


def publish_due() -> list[int]:
    """Called on a real-time timer. Publishes approved posts whose approved time has arrived."""
    if db.get_setting("publishing_paused"):
        return []
    done = []
    for p in db.q("SELECT * FROM posts WHERE status='approved' ORDER BY scheduled_at"):
        if not _due(p):
            continue
        try:
            publish(p["id"])
            done.append(p["id"])
        except Refused as e:
            log.info("post %s not published: %s", p["id"], e)
    return done
