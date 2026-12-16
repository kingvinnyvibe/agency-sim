"""Bluesky via the official AT Protocol XRPC API (https://docs.bsky.app/).

Credentials: your handle and an App Password (Settings > Privacy and security > App passwords).
Never use your main account password.
"""

import mimetypes
import re
from datetime import datetime, timezone

import httpx

PDS = "https://bsky.social"


def _session(account: dict, secret: dict) -> dict:
    r = httpx.post(f"{PDS}/xrpc/com.atproto.server.createSession",
                   json={"identifier": account["handle"], "password": secret["app_password"]}, timeout=30)
    r.raise_for_status()
    return r.json()


def verify(account: dict, secret: dict) -> str:
    return "@" + _session(account, secret)["handle"]


def _facets(text: str) -> list:
    """Make hashtags and links clickable (byte offsets, as the protocol requires)."""
    facets = []
    b = text.encode("utf-8")
    for m in re.finditer(rb"(?:^|\s)(#[^\d\s#][^\s#]*)", b):
        tag = m.group(1)
        start = m.start(1)
        facets.append({"index": {"byteStart": start, "byteEnd": start + len(tag)},
                       "features": [{"$type": "app.bsky.richtext.facet#tag", "tag": tag[1:].decode("utf-8")}]})
    for m in re.finditer(rb"https?://[^\s]+", b):
        facets.append({"index": {"byteStart": m.start(), "byteEnd": m.end()},
                       "features": [{"$type": "app.bsky.richtext.facet#link", "uri": m.group(0).decode("utf-8")}]})
    return facets


def publish(account: dict, secret: dict, text: str, media_path: str | None, post_id: int) -> str:
    s = _session(account, secret)
    h = {"Authorization": f"Bearer {s['accessJwt']}"}
    record = {"$type": "app.bsky.feed.post", "text": text, "facets": _facets(text),
              "createdAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")}
    if media_path:
        mime = mimetypes.guess_type(media_path)[0] or "image/jpeg"
        with open(media_path, "rb") as f:
            u = httpx.post(f"{PDS}/xrpc/com.atproto.repo.uploadBlob", headers=h | {"Content-Type": mime},
                           content=f.read(), timeout=120)
        u.raise_for_status()
        record["embed"] = {"$type": "app.bsky.embed.images", "images": [{"alt": "", "image": u.json()["blob"]}]}
    r = httpx.post(f"{PDS}/xrpc/com.atproto.repo.createRecord", headers=h,
                   json={"repo": s["did"], "collection": "app.bsky.feed.post", "record": record}, timeout=60)
    r.raise_for_status()
    rkey = r.json()["uri"].rsplit("/", 1)[-1]
    return f"https://bsky.app/profile/{s['handle']}/post/{rkey}"


def metrics(account: dict, secret: dict, url: str) -> dict:
    s = _session(account, secret)
    rkey = url.rstrip("/").rsplit("/", 1)[-1]
    uri = f"at://{s['did']}/app.bsky.feed.post/{rkey}"
    r = httpx.get(f"{PDS}/xrpc/app.bsky.feed.getPosts", params={"uris": uri},
                  headers={"Authorization": f"Bearer {s['accessJwt']}"}, timeout=20)
    r.raise_for_status()
    p = (r.json().get("posts") or [{}])[0]
    return {"likes": p.get("likeCount", 0), "reposts": p.get("repostCount", 0), "replies": p.get("replyCount", 0)}
