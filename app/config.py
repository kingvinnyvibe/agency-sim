"""Paths, defaults and model prices. Runtime settings live in the SQLite `settings` table."""

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("AGENCY_DATA_DIR", ROOT / "data"))
DB_PATH = DATA_DIR / "agency.db"
PROJECTS_DIR = DATA_DIR / "projects"
MEDIA_DIR = DATA_DIR / "media"
FAKE_PLATFORM_FILE = DATA_DIR / "fake_platform_posts.jsonl"
AGENTS_FILE = Path(os.environ.get("AGENCY_AGENTS_FILE", ROOT / "agents.yaml"))
# Credentials live outside the project folder so they never end up in source control.
SECRETS_DIR = Path(os.environ.get("AGENCY_SECRETS_DIR", Path.home() / ".agency_sim"))

SECTORS = [
    ("ai", "AI Specialists", "#7c4dff"),
    ("engineering", "Engineering", "#1e88e5"),
    ("marketing", "Marketing", "#f4511e"),
    ("security", "Security", "#455a64"),
    ("design", "Design", "#d81b60"),
    ("sales", "Sales", "#43a047"),
    ("social", "Social Media", "#00acc1"),
    ("support", "Support", "#fb8c00"),
    ("product", "Product", "#8e24aa"),
    ("finance", "Finance", "#6d4c41"),
]
SECTOR_IDS = [s[0] for s in SECTORS]
SECTOR_NAMES = {s[0]: s[1] for s in SECTORS}
SECTOR_COLORS = {s[0]: s[2] for s in SECTORS} | {"hq": "#ffb300"}

# USD per million tokens (input, output). Update if prices change.
MODEL_PRICES = {
    "claude-fable-5-2": (8.0, 40.0),
    "claude-opus-5-5": (4.0, 20.0),
    "claude-opus-5": (5.0, 25.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-sonnet-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
}
DEFAULT_PRICE = (4.0, 20.0)
WEB_SEARCH_PRICE = 0.01  # USD per search

# Models that accept the server-side refusal fallback parameter.
FALLBACK_MODELS = {"claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5"}

DEFAULT_SETTINGS = {
    "dry_run": not bool(os.environ.get("ANTHROPIC_API_KEY")),
    "model_lead": os.environ.get("AGENCY_MODEL_LEAD", "claude-opus-5-5"),
    "model_specialist": os.environ.get("AGENCY_MODEL_SPECIALIST", "claude-sonnet-5-5"),
    "effort_lead": "high",
    "effort_specialist": "medium",
    "default_project_budget": 5.0,
    "global_budget": None,
    "web_search": False,
    "auto_mode": False,
    "publishing_paused": False,
    "weekends_off": True,
    "season_days": 7,
    "work_start": "09:00",
    "work_end": "17:00",
    "speed": 1.0,          # simulated minutes per real second
    "sim_minutes": 6 * 60,  # day 0 (a Monday in spring), 06:00
}

SPEEDS = [0, 1, 10, 60, 240]


def price_for(model: str) -> tuple[float, float]:
    return MODEL_PRICES.get(model, DEFAULT_PRICE)


def cost_usd(model: str, input_tokens: int, output_tokens: int, searches: int = 0) -> float:
    pin, pout = price_for(model)
    return input_tokens / 1e6 * pin + output_tokens / 1e6 * pout + searches * WEB_SEARCH_PRICE
