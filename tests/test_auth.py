"""Password protection when hosted online."""

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("AGENCY_PASSWORD", "correct horse battery")
    from app import auth, main
    auth._failures.clear()
    with TestClient(main.app) as c:
        yield c


def test_everything_requires_sign_in(client):
    assert client.get("/api/state").status_code == 401
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert client.post("/api/settings", json={"dry_run": False}).status_code == 401
    assert client.post("/api/posts/1/approve", json={}).status_code == 401


def test_wrong_password_is_refused(client):
    r = client.post("/login", data={"password": "nope"}, follow_redirects=False)
    assert r.status_code == 401 and "agency_session" not in r.cookies
    assert client.get("/api/state").status_code == 401


def test_right_password_signs_in_and_out(client):
    r = client.post("/login", data={"password": "correct horse battery"}, follow_redirects=False)
    assert r.status_code == 303 and "agency_session" in r.cookies
    assert client.get("/api/state").status_code == 200
    client.get("/logout")
    client.cookies.clear()
    assert client.get("/api/state").status_code == 401


def test_forged_cookie_is_refused(client):
    client.cookies.set("agency_session", "9999999999.deadbeef")
    assert client.get("/api/state").status_code == 401


def test_hosted_mode_refuses_to_start_without_a_password(monkeypatch):
    from app import auth
    monkeypatch.setenv("AGENCY_REQUIRE_PASSWORD", "1")
    monkeypatch.delenv("AGENCY_PASSWORD", raising=False)
    with pytest.raises(RuntimeError):
        auth.check_startup()
