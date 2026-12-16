"""Password protection for hosting online.

Set AGENCY_PASSWORD to turn it on. Every page and API call then needs a signed session cookie,
obtained by signing in at /login. Without AGENCY_PASSWORD (local use) there is no login.
"""

import hashlib
import hmac
import html
import os
import secrets
import asyncio
import time

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from . import config

COOKIE = "agency_session"
MAX_AGE = 30 * 24 * 3600
_failures: dict[str, list[float]] = {}


def password() -> str | None:
    return os.environ.get("AGENCY_PASSWORD") or None


def check_startup():
    if os.environ.get("AGENCY_REQUIRE_PASSWORD") and len(password() or "") < 10:
        raise RuntimeError("AGENCY_PASSWORD must be set (at least 10 characters) before the app can run online.")


def _secret() -> bytes:
    env = os.environ.get("AGENCY_SESSION_SECRET")
    if env:
        return env.encode()
    f = config.DATA_DIR / "session_secret"
    if not f.exists():
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(secrets.token_hex(32))
    # Changing the password signs everyone out.
    return f.read_text().strip().encode() + hashlib.sha256((password() or "").encode()).digest()


def _sign(expiry: int) -> str:
    return f"{expiry}.{hmac.new(_secret(), str(expiry).encode(), hashlib.sha256).hexdigest()}"


def valid(token: str | None) -> bool:
    if not token or "." not in token:
        return False
    exp, _ = token.split(".", 1)
    return exp.isdigit() and int(exp) > time.time() and hmac.compare_digest(token, _sign(int(exp)))


OPEN_PATHS = {"/login", "/logout"}


async def middleware(request: Request, call_next):
    if not password() or request.url.path in OPEN_PATHS or valid(request.cookies.get(COOKIE)):
        return await call_next(request)
    if request.url.path.startswith("/api/"):
        return JSONResponse({"detail": "Please sign in."}, status_code=401)
    return RedirectResponse("/login", status_code=303)


def _page(msg: str = "") -> HTMLResponse:
    return HTMLResponse(f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Sign in · AI Agency</title>
<style>body{{margin:0;min-height:100vh;display:grid;place-items:center;background:#10223a;font:16px/1.5 system-ui,sans-serif}}
form{{background:#fff;padding:28px;border-radius:14px;width:min(360px,92vw);display:flex;flex-direction:column;gap:12px}}
h1{{margin:0;font-size:22px;color:#10223a}}input{{font:inherit;padding:10px;border:1px solid #ccd;border-radius:8px}}
button{{font:600 16px system-ui;min-height:44px;border:0;border-radius:8px;background:#ff7a1a;color:#10223a;cursor:pointer}}
p{{margin:0;color:#c62828}}</style></head><body>
<form method="post" action="/login"><h1>AI Agency</h1><label for="pw">Password</label>
<input id="pw" name="password" type="password" autocomplete="current-password" autofocus required>
{f"<p>{html.escape(msg)}</p>" if msg else ""}<button type="submit">Sign in</button></form></body></html>""",
                        status_code=401 if msg else 200)


def login_page() -> HTMLResponse:
    return _page()


async def login_submit(request: Request):
    ip = request.client.host if request.client else "?"
    now = time.time()
    recent = [t for t in _failures.get(ip, []) if now - t < 900]
    _failures[ip] = recent
    if len(recent) >= 10:
        return _page("Too many attempts. Try again in 15 minutes.")
    form = await request.form()
    given = str(form.get("password", ""))
    if not password() or not hmac.compare_digest(given.encode(), password().encode()):
        recent.append(now)
        await asyncio.sleep(1)  # slow down guessing
        return _page("Wrong password.")
    _failures.pop(ip, None)
    resp = RedirectResponse("/", status_code=303)
    resp.set_cookie(COOKIE, _sign(int(now) + MAX_AGE), max_age=MAX_AGE, httponly=True, samesite="lax",
                    secure=request.url.scheme == "https")
    return resp


def logout():
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie(COOKIE)
    return resp
