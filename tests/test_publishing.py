"""The approval rule: nothing publishes without an explicit approval of that exact item."""

import time
from datetime import datetime, timedelta, timezone

import pytest

from app import db, publishing
from app.publishing import Refused


def _project():
    return db.ex("INSERT INTO projects(name, budget_usd, created_at) VALUES ('t', 5, ?)", (db.now_iso(),))


def _post(when=None, agent="soc_content"):
    pid = _project()
    return publishing.create(pid, None, agent, {"platform": "fake", "text": "Hello world", "hashtags": "#test",
                                                "scheduled_at": when})


def _future(seconds):
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).replace(microsecond=0).isoformat()


def test_unapproved_post_is_refused():
    post_id = _post()
    with pytest.raises(Refused, match="not approved"):
        publishing.publish(post_id)
    assert publishing.get(post_id)["status"] == "needs_approval"
    assert db.q("SELECT * FROM publish_log") == []


def test_approved_post_publishes_and_is_logged_with_approval():
    post_id = _post()
    publishing.approve(post_id, publish_now=True)
    p = publishing.publish(post_id)
    assert p["status"] == "published" and p["live_url"] == f"/fake/{post_id}"
    log = db.q("SELECT * FROM publish_log")
    assert len(log) == 1 and log[0]["status"] == "published" and log[0]["url"]
    appr = db.q1("SELECT * FROM approvals WHERE id=?", (log[0]["approval_id"],))
    assert appr["kind"] == "post" and appr["ref_id"] == post_id and log[0]["approved_at"] == appr["approved_at"]


def test_edit_after_approval_requires_new_approval():
    post_id = _post()
    publishing.approve(post_id, publish_now=True)
    publishing.edit(post_id, {"text": "Changed after approval"}, by="agent soc_content")
    assert publishing.get(post_id)["status"] == "needs_approval"
    with pytest.raises(Refused):
        publishing.publish(post_id)
    assert publishing.publish_due() == []


def test_content_changed_behind_the_queue_is_refused():
    """Even if a bug changed the text without resetting the status, the approval hash no longer matches."""
    post_id = _post()
    publishing.approve(post_id, publish_now=True)
    db.ex("UPDATE posts SET text='sneaky change' WHERE id=?", (post_id,))
    assert publishing.get(post_id)["status"] == "approved"
    with pytest.raises(Refused, match="no approval matches"):
        publishing.publish(post_id)


def test_schedule_change_requires_new_approval():
    post_id = _post(_future(3600))
    publishing.approve(post_id)
    publishing.edit(post_id, {"scheduled_at": _future(60)})
    assert publishing.get(post_id)["status"] == "needs_approval"
    with pytest.raises(Refused):
        publishing.publish(post_id)


def test_rejected_post_never_publishes():
    post_id = _post()
    publishing.reject(post_id, "")
    assert publishing.get(post_id)["status"] == "rejected"
    with pytest.raises(Refused):
        publishing.publish(post_id)
    assert publishing.publish_due() == []
    with pytest.raises(Refused):
        publishing.approve(post_id)  # a final rejection can't be approved without a new revision


def test_reject_with_notes_creates_revision_that_needs_approval_again():
    post_id = _post()
    publishing.reject(post_id, "make it shorter")
    assert publishing.get(post_id)["status"] == "revising"
    job = db.q1("SELECT * FROM assignments WHERE post_id=?", (post_id,))
    assert job["kind"] == "post_revision" and job["agent_id"] == "soc_content"
    publishing.apply_revision(post_id, {"text": "Shorter", "hashtags": "#test"}, "soc_content")
    assert publishing.get(post_id)["status"] == "needs_approval"
    with pytest.raises(Refused):
        publishing.publish(post_id)


def test_scheduled_post_waits_for_its_approved_time():
    post_id = _post(_future(2))
    publishing.approve(post_id)
    with pytest.raises(Refused, match="not due"):
        publishing.publish(post_id)
    assert publishing.publish_due() == []
    time.sleep(2.2)
    assert publishing.publish_due() == [post_id]
    assert publishing.get(post_id)["status"] == "published"


def test_pause_switch_stops_all_publishing():
    post_id = _post()
    publishing.approve(post_id, publish_now=True)
    db.set_setting("publishing_paused", True)
    with pytest.raises(Refused, match="paused"):
        publishing.publish(post_id)
    assert publishing.publish_due() == []
    db.set_setting("publishing_paused", False)
    assert publishing.publish_due() == [post_id]


def test_post_publishes_only_once():
    post_id = _post()
    publishing.approve(post_id, publish_now=True)
    publishing.publish(post_id)
    with pytest.raises(Refused):
        publishing.publish(post_id)
    assert len(db.q("SELECT * FROM publish_log")) == 1


def test_failure_is_logged_and_not_retried(monkeypatch):
    from app.platforms import fake

    def boom(*a, **k):
        raise RuntimeError("platform down")
    monkeypatch.setattr(fake, "publish", boom)
    post_id = _post()
    publishing.approve(post_id, publish_now=True)
    publishing.publish(post_id)
    p = publishing.get(post_id)
    assert p["status"] == "failed" and "platform down" in p["error"]
    assert publishing.publish_due() == []  # never retried silently
    log = db.q("SELECT * FROM publish_log")
    assert len(log) == 1 and log[0]["status"] == "failed"


def test_published_post_cannot_be_edited():
    post_id = _post()
    publishing.approve(post_id, publish_now=True)
    publishing.publish(post_id)
    with pytest.raises(Refused):
        publishing.edit(post_id, {"text": "x"})


def test_no_account_means_no_approval():
    pid = _project()
    post_id = publishing.create(pid, None, "soc_content", {"platform": "mastodon", "text": "Hi", "hashtags": ""})
    with pytest.raises(Refused, match="no mastodon account"):
        publishing.approve(post_id, publish_now=True)


def test_dry_run_never_calls_real_platforms(monkeypatch):
    from app.platforms import mastodon

    def real_call(*a, **k):
        raise AssertionError("a real platform was called in dry-run mode")
    monkeypatch.setattr(mastodon, "publish", real_call)
    aid = db.ex("INSERT INTO accounts(platform, label, instance_url, created_at) VALUES ('mastodon','m','https://x.example',?)", (db.now_iso(),))
    pid = _project()
    post_id = publishing.create(pid, None, "soc_content", {"platform": "mastodon", "text": "Hi", "hashtags": ""})
    publishing.edit(post_id, {"account_id": aid})
    publishing.approve(post_id, publish_now=True)
    assert publishing.publish(post_id)["status"] == "published"
    assert db.q1("SELECT dry_run FROM publish_log")["dry_run"] == 1
