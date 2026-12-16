"""Loads and saves agent definitions from agents.yaml (the editable source of truth)."""

import threading

import yaml

from . import config

_lock = threading.Lock()
_agents: dict[str, dict] = {}


def _minutes(v) -> int:
    """Accept '07:30', 7:30 (YAML may read it as 450 = minutes) or an int of minutes."""
    if isinstance(v, int):
        return v
    h, m = str(v).strip().split(":")
    return int(h) * 60 + int(m)


def _validate(raw: list[dict]) -> dict[str, dict]:
    out = {}
    for a in raw:
        for key in ("id", "name", "sector", "role", "home", "office", "system_prompt", "schedule"):
            if key not in a:
                raise ValueError(f"agent {a.get('id', '?')} is missing '{key}'")
        if a["sector"] not in config.SECTOR_IDS + ["hq"]:
            raise ValueError(f"agent {a['id']} has unknown sector {a['sector']}")
        s = a["schedule"]
        a["sched_min"] = {
            "wake": _minutes(s.get("wake", "06:30")),
            "breakfast": _minutes(s.get("breakfast", "07:15")),
            "lunch": _minutes(s.get("lunch", "12:00")),
            "lunch_minutes": int(s.get("lunch_minutes", 60)),
            "dinner": _minutes(s.get("dinner", "19:00")),
            "sleep": _minutes(s.get("sleep", "23:00")),
            "work_offset": int(s.get("work_offset_min", 0)),
        }
        a["workload"] = int(a.get("workload", 3))
        a["is_lead"] = bool(a.get("is_lead", False))
        a["color"] = config.SECTOR_COLORS.get(a["sector"], "#999")
        out[a["id"]] = a
    for sec in config.SECTOR_IDS:
        members = [a for a in out.values() if a["sector"] == sec]
        if members and sum(a["is_lead"] for a in members) != 1:
            raise ValueError(f"sector {sec} must have exactly one lead")
    return out


def load():
    global _agents
    if not config.AGENTS_FILE.exists():  # first start with a separate data volume: copy the defaults
        config.AGENTS_FILE.parent.mkdir(parents=True, exist_ok=True)
        config.AGENTS_FILE.write_text((config.ROOT / "agents.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    with open(config.AGENTS_FILE, encoding="utf-8") as f:
        data = yaml.safe_load(f)
    with _lock:
        _agents = _validate(data["agents"])


def all_agents() -> dict[str, dict]:
    if not _agents:
        load()
    return _agents


def get(agent_id: str) -> dict | None:
    return all_agents().get(agent_id)


def sector_members(sector: str) -> list[dict]:
    return [a for a in all_agents().values() if a["sector"] == sector]


def sector_lead(sector: str) -> dict | None:
    return next((a for a in sector_members(sector) if a["is_lead"]), None)


EDITABLE = ("name", "role", "system_prompt", "workload")


def update(agent_id: str, changes: dict):
    """Write edits for one agent back to agents.yaml, keeping the file's header comment."""
    with open(config.AGENTS_FILE, encoding="utf-8") as f:
        text = f.read()
    header = "".join(line + "\n" for line in text.splitlines() if line.startswith("#"))
    data = yaml.safe_load(text)
    for a in data["agents"]:
        if a["id"] == agent_id:
            for k in EDITABLE:
                if k in changes:
                    a[k] = int(changes[k]) if k == "workload" else str(changes[k])
            if "schedule" in changes:
                a["schedule"].update({k: v for k, v in changes["schedule"].items()
                                      if k in ("wake", "breakfast", "lunch", "dinner", "sleep", "work_offset_min")})
            break
    else:
        raise KeyError(agent_id)
    _validate([dict(x) for x in data["agents"]])  # refuse edits that break the file
    with open(config.AGENTS_FILE, "w", encoding="utf-8") as f:
        f.write(header + yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=100))
    load()


def public(a: dict) -> dict:
    return {k: a[k] for k in ("id", "name", "sector", "role", "is_lead", "workload", "home", "office",
                               "system_prompt", "schedule", "color")}
