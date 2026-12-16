"""Mastodon via its official REST API (https://docs.joinmastodon.org/methods/statuses/).

Credentials: an access token created in your instance under Preferences > Development > New application,
with the scopes write:statuses, write:media and read:accounts.
"""

import mimetypes
import time
import uuid

import httpx


def _h(secret):
    return {"Authorization": f"Bearer {secret['access_token']}"}


def verify(account: dict, secret: dict) -> str:
    r = httpx.get(f"{account['instance_url']}/api/v1/accounts/verify_credentials", headers=_h(secret), timeout=20)
    r.raise_for_status()
    return "@" + r.json()["acct"]


def publish(account: dict, secret: dict, text: str, media_path: str | None, post_id: int) -> str:
    base = account["instance_url"]
    data = {"status": text, "visibility": "public"}
    if media_path:
        with open(media_path, "rb") as f:
            mime = mimetypes.guess_type(media_path)[0] or "application/octet-stream"
            m = httpx.post(f"{base}/api/v2/media", headers=_h(secret), files={"file": (media_path, f, mime)}, timeout=120)
        m.raise_for_status()
        media = m.json()
        # Large files are processed asynchronously (HTTP 202): wait until the media has a URL.
        for _ in range(30):
            if media.get("url"):
                break
            time.sleep(2)
            media = httpx.get(f"{base}/api/v1/media/{media['id']}", headers=_h(secret), timeout=20).json()
        data["media_ids[]"] = media["id"]
    # Idempotency key: a network retry can never create a second copy of the same approved post.
    headers = _h(secret) | {"Idempotency-Key": f"agency-sim-post-{post_id}-{uuid.uuid5(uuid.NAMESPACE_URL, text)}"}
    r = httpx.post(f"{base}/api/v1/statuses", headers=headers, data=data, timeout=60)
    r.raise_for_status()
    return r.json()["url"]


def metrics(account: dict, secret: dict, url: str) -> dict:
    status_id = url.rstrip("/").rsplit("/", 1)[-1]
    r = httpx.get(f"{account['instance_url']}/api/v1/statuses/{status_id}", headers=_h(secret), timeout=20)
    r.raise_for_status()
    j = r.json()
    return {"likes": j.get("favourites_count", 0), "reposts": j.get("reblogs_count", 0), "replies": j.get("replies_count", 0)}
