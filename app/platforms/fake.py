"""A simulated platform for testing. "Publishing" appends to a local file; the post is viewable in the app."""

import json

from .. import config, db


def publish(account: dict, secret: dict | None, text: str, media_path: str | None, post_id: int) -> str:
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    with open(config.FAKE_PLATFORM_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps({"post_id": post_id, "account": account["label"], "text": text,
                            "media": bool(media_path), "at": db.now_iso()}) + "\n")
    return f"/fake/{post_id}"


def verify(account: dict, secret: dict | None) -> str:
    return account["label"]


def metrics(account, secret, url):
    return {"likes": 0, "reposts": 0, "replies": 0}
