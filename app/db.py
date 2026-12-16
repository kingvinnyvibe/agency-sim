"""SQLite persistence. One short-lived connection per operation; WAL mode for concurrent readers."""

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone

from . import config

_write_lock = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS projects (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  budget_usd REAL NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id INTEGER NOT NULL REFERENCES projects(id),
  text TEXT NOT NULL,
  status TEXT NOT NULL,           -- planning, plan_ready, plan_error, running, budget_paused, completed, cancelled
  task_type TEXT,
  plan_json TEXT,
  estimate_usd REAL DEFAULT 0,
  status_note TEXT,
  final_report TEXT,
  created_at TEXT NOT NULL,
  completed_at TEXT
);

CREATE TABLE IF NOT EXISTS stages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id INTEGER NOT NULL REFERENCES tasks(id),
  idx INTEGER NOT NULL,
  sector TEXT NOT NULL,
  goal TEXT,
  status TEXT NOT NULL,           -- idle, queued, working, waiting_approval, done, redo
  lead_agent_id TEXT,
  combined_output TEXT,
  notes TEXT,
  approved_at TEXT
);

CREATE TABLE IF NOT EXISTS assignments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id INTEGER NOT NULL,
  task_id INTEGER,
  stage_id INTEGER,
  post_id INTEGER,
  agent_id TEXT NOT NULL,
  kind TEXT NOT NULL,             -- work, combine, post_revision
  step INTEGER DEFAULT 1,
  instructions TEXT,
  output_type TEXT DEFAULT 'document',  -- document, code, posts
  status TEXT NOT NULL,           -- queued, working, done, approved, error, redo
  api_state TEXT DEFAULT 'none',  -- none, running, done, error
  output TEXT,
  files_json TEXT,
  posts_json TEXT,
  error TEXT,
  notes TEXT,
  edited INTEGER DEFAULT 0,
  sim_progress REAL DEFAULT 0,
  sim_required REAL DEFAULT 120,
  attempt INTEGER DEFAULT 0,
  cost_usd REAL DEFAULT 0,
  updated_at TEXT
);

CREATE TABLE IF NOT EXISTS accounts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  platform TEXT NOT NULL,         -- fake, mastodon, bluesky
  label TEXT NOT NULL,
  handle TEXT,
  instance_url TEXT,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS posts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id INTEGER NOT NULL,
  task_id INTEGER,
  agent_id TEXT,
  platform TEXT NOT NULL,
  account_id INTEGER,
  text TEXT NOT NULL,
  hashtags TEXT DEFAULT '',
  media_path TEXT,
  media_note TEXT,
  scheduled_at TEXT,              -- ISO 8601 UTC, real time
  status TEXT NOT NULL,           -- needs_approval, approved, rejected, revising, publishing, published, failed
  notes TEXT,
  live_url TEXT,
  error TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS approvals (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL,             -- plan, stage, assignment, post
  ref_id INTEGER NOT NULL,
  content_hash TEXT,
  note TEXT,
  revoked INTEGER DEFAULT 0,
  approved_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS publish_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  post_id INTEGER NOT NULL,
  project_id INTEGER,
  platform TEXT,
  account_label TEXT,
  attempted_at TEXT NOT NULL,
  status TEXT NOT NULL,           -- published, failed
  url TEXT,
  error TEXT,
  approval_id INTEGER,
  approved_at TEXT,
  dry_run INTEGER DEFAULT 0,
  text_snapshot TEXT
);

CREATE TABLE IF NOT EXISTS usage (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id INTEGER,
  task_id INTEGER,
  assignment_id INTEGER,
  model TEXT,
  input_tokens INTEGER,
  output_tokens INTEGER,
  searches INTEGER DEFAULT 0,
  cost_usd REAL,
  created_at TEXT NOT NULL
);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def connect() -> sqlite3.Connection:
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(config.DB_PATH, timeout=30, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA foreign_keys=ON")
    return c


@contextmanager
def tx():
    """A write transaction. Serialised across threads so read-check-write sequences are atomic."""
    with _write_lock:
        c = connect()
        try:
            c.execute("BEGIN IMMEDIATE")
            yield c
            c.commit()
        except Exception:
            c.rollback()
            raise
        finally:
            c.close()


def init():
    with _write_lock:
        c = connect()
        c.executescript(SCHEMA)
        for k, v in config.DEFAULT_SETTINGS.items():
            c.execute("INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)", (k, json.dumps(v)))
        if not c.execute("SELECT 1 FROM accounts WHERE platform='fake'").fetchone():
            c.execute("INSERT INTO accounts(platform, label, handle, created_at) VALUES ('fake','Fake platform (test)','@agency_test',?)",
                      (now_iso(),))
        c.commit()
        c.close()


def q(sql: str, args=()) -> list[dict]:
    c = connect()
    try:
        return [dict(r) for r in c.execute(sql, args).fetchall()]
    finally:
        c.close()


def q1(sql: str, args=()) -> dict | None:
    rows = q(sql, args)
    return rows[0] if rows else None


def ex(sql: str, args=()) -> int:
    with tx() as c:
        cur = c.execute(sql, args)
        return cur.lastrowid


def get_setting(key: str):
    row = q1("SELECT value FROM settings WHERE key=?", (key,))
    if row is None:
        return config.DEFAULT_SETTINGS.get(key)
    return json.loads(row["value"])


def all_settings() -> dict:
    out = dict(config.DEFAULT_SETTINGS)
    for r in q("SELECT key, value FROM settings"):
        out[r["key"]] = json.loads(r["value"])
    return out


def set_setting(key: str, value):
    ex("INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
       (key, json.dumps(value)))
