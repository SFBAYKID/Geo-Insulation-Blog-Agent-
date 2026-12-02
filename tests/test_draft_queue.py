"""Pre-written draft queue: ordering, pre-write job, refresh, Wednesday choice and alerts."""

import json
from datetime import date, datetime
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pytest

from geo_blog import (
    draft_queue,
    draft_refresh,
    prewrite,
    research_queue,
    research_queue_monitor,
    site_preview,
    weekly,
)
from geo_blog.settings import Settings
from geo_blog.store import Store

ZONE = ZoneInfo("America/Los_Angeles")


def settings(tmp_path, **extra):
    options = dict(
        _env_file=None,
        storage_dir=tmp_path,
        draft_queue_enabled=True,
        website_checks_remote=True,
        website_preview_enabled=True,
        website_repository=site_preview.REPOSITORY,
    )
    options.update(extra)
    return Settings(**options)


def finished(tmp_path, store, draft_id, status="ready", commit="old"):
    payload = {
        "front_matter": {"title": "T " + draft_id, "slug": "slug-" + draft_id},
        "topic": {"keyword": "kw " + draft_id, "research_record_id": "rec" + draft_id},
        "preview_commit": commit,
        "preview_url": "https://x.vercel.app/blog/slug-" + draft_id + "/",
        "pr_url": "https://github.com/x/pull/1",
    }
    store.reserve(draft_id, "run:" + draft_id, "topic-" + draft_id)
    store.save(draft_id, payload)
    if status != "ready":
        with store.db() as db:
            db.execute("UPDATE drafts SET status=? WHERE id=?", (status, draft_id))
    root = tmp_path / draft_id
    (root / "website").mkdir(parents=True, exist_ok=True)
    (root / "website-preview.json").write_text(
        json.dumps({"state": "ready", "preview_commit": commit, "branch": "feat/b-" + draft_id})
    )
    return payload


# Queue state


def test_queue_orders_oldest_first_and_drops_unreusable(tmp_path):
    store = Store(tmp_path)
    for draft_id in ("a", "b", "c"):
        finished(tmp_path, store, draft_id)
        draft_queue.add(store, draft_id)
    draft_queue.add(store, "a")  # re-adding is a no-op
    with store.db() as db:
        db.execute("UPDATE drafts SET status='rejected' WHERE id='b'")
    assert draft_queue.ready_ids(store) == ["a", "c"]
    assert draft_queue.get(store, "b")["state"] == draft_queue.DROPPED
    with pytest.raises(ValueError):
        draft_queue.mark(store, "a", "bogus")
    with pytest.raises(ValueError):
        draft_queue.mark(store, "missing", draft_queue.READY)


def test_migrates_single_slot_draft_once(tmp_path):
    s = settings(tmp_path)
    store = Store(tmp_path)
    finished(tmp_path, store, "old1")
    weekly.staged_path(s).write_text(json.dumps({"draft_id": "old1"}))
    draft_queue.migrate_staged(s, store)
    assert not weekly.staged_path(s).exists()
    assert draft_queue.get(store, "old1")["record_id"] == "recold1"
    assert draft_queue.ready_ids(store) == ["old1"]


@pytest.mark.parametrize(
    "today,expected",
    [(date(2026, 12, 7), date(2026, 12, 9)), (date(2026, 12, 9), date(2026, 12, 9))],
)
def test_next_wednesday(today, expected):
    assert draft_queue.next_wednesday(today) == expected


# Pre-write job

MONDAY = datetime(2026, 12, 7, 11, tzinfo=ZONE)


def test_prewrite_disabled_wednesday_and_full_do_nothing(tmp_path, monkeypatch):
    store = Store(tmp_path)
    run_daily = Mock()
    monkeypatch.setattr("geo_blog.cli.run_daily", run_daily)
    assert prewrite.run(settings(tmp_path, draft_queue_enabled=False), store)["status"] == (
        "disabled"
    )
    wednesday = datetime(2026, 12, 9, 11, tzinfo=ZONE)
    assert prewrite.run(settings(tmp_path), store, now=wednesday)["status"] == "publishing_day"
    for draft_id in ("a", "b"):
        finished(tmp_path, store, draft_id)
        draft_queue.add(store, draft_id)
    full = prewrite.run(settings(tmp_path, draft_queue_target=2), store, now=MONDAY)
    assert full == {"status": "full", "ready": 2}
    run_daily.assert_not_called()


def test_prewrite_writes_one_queues_and_notes_planned_date(tmp_path, monkeypatch):
    s = settings(tmp_path)
    store = Store(tmp_path)
    finished(tmp_path, store, "a")
    draft_queue.add(store, "a")
    monkeypatch.setattr(research_queue_monitor, "proposed_count", lambda *args: 4)

    def run_daily(settings_arg, store_arg, **options):
        assert options == {"send": True, "request_key": "prewrite:2026-12-07"}
        assert settings_arg.basecamp_draft_ready_enabled is False
        finished(tmp_path, store_arg, "b")
        (tmp_path / "b" / "topic.json").write_text(
            json.dumps({"research_record_id": "recb", "research_claimed_at": "t"})
        )
        return "b"

    notes = []
    monkeypatch.setattr("geo_blog.cli.run_daily", run_daily)
    monkeypatch.setattr(
        "geo_blog.research_lifecycle.add_review_note",
        lambda settings_arg, topic, text: notes.append(text),
    )
    result = prewrite.run(s, store, now=MONDAY)
    assert result == {
        "status": "queued",
        "draft_id": "b",
        "position": 2,
        "planned_for": "2026-12-16",
    }
    assert draft_queue.ready_ids(store) == ["a", "b"]
    assert notes == [
        "Pre-written 2026-12-07; preview https://x.vercel.app/blog/slug-b/; queued #2, "
        "planned for about 2026-12-16."
    ]
    # One attempt per Pacific date, even after success.
    assert prewrite.run(s, store, now=MONDAY)["status"] == "already_attempted"


def test_prewrite_skips_without_proposed_topics(tmp_path, monkeypatch):
    s = settings(tmp_path, blog_queue_source="research")
    run_daily = Mock()
    monkeypatch.setattr("geo_blog.cli.run_daily", run_daily)
    monkeypatch.setattr(research_queue_monitor, "proposed_count", lambda *args: 0)
    assert prewrite.run(s, Store(tmp_path), now=MONDAY) == {"status": "no_topic", "ready": 0}
    run_daily.assert_not_called()


def test_prewrite_failure_alerts_privately_and_is_not_replayed(tmp_path, monkeypatch):
    s = settings(tmp_path)
    monkeypatch.setattr(research_queue_monitor, "proposed_count", lambda *args: 3)
    monkeypatch.setattr("geo_blog.cli.run_daily", Mock(side_effect=RuntimeError("boom")))
    alerts = []
    monkeypatch.setattr(weekly, "private_alert", lambda settings_arg, text: alerts.append(text))
    result = prewrite.run(s, Store(tmp_path), now=MONDAY)
    assert result == {"status": "needs_inspection", "error": "RuntimeError"}
    assert "Nothing was published" in alerts[0]
    assert prewrite.run(s, Store(tmp_path), now=MONDAY)["status"] == "already_attempted"


# Refresh


@pytest.fixture
def git(monkeypatch):
    calls = []
    state = {"head": "old", "fail_on": None}

    def command(args, cwd):
        calls.append(args)
        if state["fail_on"] and args[:2] == state["fail_on"]:
            raise RuntimeError("Preview command failed")
        if args[:3] == ["git", "rev-parse", "HEAD"]:
            return state["head"]
        if args[:3] == ["git", "rev-parse", "FETCH_HEAD"]:
            return "main2"
        if args[:2] == ["git", "commit"]:
            state["head"] = "new"
        if args[:3] == ["git", "reset", "--hard"]:
            state["head"] = "old" if args[3] == "old" else "main2"
        return ""

    monkeypatch.setattr(site_preview, "command", command)
    monkeypatch.setattr(
        site_preview, "deployment_url", lambda checkout, sha: "https://n.vercel.app"
    )
    monkeypatch.setattr(site_preview, "require_ci_quality", Mock())
    monkeypatch.setattr(
        "geo_blog.remote_quality.artifact_quality", lambda checkout, sha, slug: {"sha": sha}
    )
    monkeypatch.setattr(research_queue, "live_paths", lambda: {"/blog/other/"})
    exports = []
    monkeypatch.setattr(
        "geo_blog.site_export.export_post",
        lambda draft, checkout, day: exports.append(day) or ["src/data/posts.js"],
    )
    return calls, state, exports


def test_refresh_reexports_on_main_with_publish_date_and_exact_lease(tmp_path, git):
    calls, state, exports = git
    store = Store(tmp_path)
    finished(tmp_path, store, "a")
    draft_queue.add(store, "a")
    payload = draft_refresh.refresh(settings(tmp_path), store, "a", "2026-12-09")
    assert exports == ["2026-12-09"]
    assert [
        "git",
        "push",
        "--force-with-lease=refs/heads/feat/b-a:old",
        "origin",
        "HEAD:refs/heads/feat/b-a",
    ] in calls
    assert payload["preview_commit"] == "new"
    assert payload["preview_url"] == "https://n.vercel.app/blog/slug-a/"
    assert json.loads(store.required("a")["payload"])["preview_commit"] == "new"
    receipt = json.loads((tmp_path / "a" / "website-preview.json").read_text())
    assert receipt["preview_commit"] == receipt["ci_quality_commit"] == "new"
    row = draft_queue.get(store, "a")
    assert (row["refreshed_for"], row["refreshed_base"]) == ("2026-12-09", "main2")
    # Same Wednesday and unchanged main: nothing is rebuilt or pushed again.
    calls.clear()
    draft_refresh.refresh(settings(tmp_path), store, "a", "2026-12-09")
    assert not any(args[:2] == ["git", "push"] for args in calls)


def test_refresh_refuses_a_slug_already_live(tmp_path, git, monkeypatch):
    store = Store(tmp_path)
    finished(tmp_path, store, "a")
    monkeypatch.setattr(research_queue, "live_paths", lambda: {"/blog/slug-a/"})
    with pytest.raises(ValueError, match="already live"):
        draft_refresh.refresh(settings(tmp_path), store, "a", "2026-12-09")


def test_refresh_failure_before_push_restores_checked_commit(tmp_path, git):
    calls, state, _ = git
    state["fail_on"] = ["git", "commit"]
    store = Store(tmp_path)
    finished(tmp_path, store, "a")
    with pytest.raises(RuntimeError):
        draft_refresh.refresh(settings(tmp_path), store, "a", "2026-12-09")
    assert calls[-2:] == [["git", "reset", "--hard", "old"], ["git", "clean", "-fd"]]
    assert not any(args[:2] == ["git", "push"] for args in calls)
    assert json.loads((tmp_path / "a" / "queue-refresh.json").read_text())["state"] == "restored"


def test_refresh_refuses_a_changed_checkout(tmp_path, git):
    _, state, _ = git
    state["head"] = "someone-else"
    store = Store(tmp_path)
    finished(tmp_path, store, "a")
    with pytest.raises(ValueError, match="changed after review"):
        draft_refresh.refresh(settings(tmp_path), store, "a", "2026-12-09")


# Monday and Wednesday


def test_wednesday_parks_failed_refresh_and_uses_next_ready(tmp_path, monkeypatch):
    s = settings(
        tmp_path,
        production_delivery_enabled=True,
        publishing_enabled=True,
        slack_production_channel_id="C_PROD_TEST",
        slack_approver_ids="U_TEST",
    )
    store = Store(tmp_path)
    for draft_id in ("a", "b"):
        finished(tmp_path, store, draft_id)
        draft_queue.add(store, draft_id)

    def refresh(settings_arg, store_arg, draft_id, day):
        if draft_id == "a":
            raise ValueError("conflict")
        return {}

    monkeypatch.setattr(draft_refresh, "refresh", refresh)
    shared = []
    monkeypatch.setattr(weekly, "share", lambda settings_arg, store_arg, d: shared.append(d))
    alerts = []
    monkeypatch.setattr(weekly, "private_alert", lambda settings_arg, text: alerts.append(text))
    assert weekly.run_weekly(s, store) == "b"
    assert shared == ["b"]
    assert draft_queue.get(store, "a")["state"] == draft_queue.NEEDS_FIX
    assert draft_queue.get(store, "b")["state"] == draft_queue.ARMED
    assert 'The queued blog "kw a" could not be refreshed' in alerts[0]


def test_monday_refreshes_head_for_coming_wednesday(tmp_path, monkeypatch):
    s = settings(tmp_path)
    store = Store(tmp_path)
    finished(tmp_path, store, "a")
    draft_queue.add(store, "a")
    days = []
    monkeypatch.setattr(
        draft_refresh, "refresh", lambda settings_arg, store_arg, d, day: days.append((d, day))
    )
    monkeypatch.setattr(weekly, "pacific_today", lambda settings_arg: date(2026, 12, 7))
    run_daily = Mock()
    monkeypatch.setattr("geo_blog.cli.run_daily", run_daily)
    assert weekly.stage_test(s, store) == "a"
    assert days == [("a", "2026-12-09")]
    run_daily.assert_not_called()


# Queue alert


def test_queue_alert_reports_both_counts(tmp_path):
    s = settings(tmp_path, research_queue_monitor_enabled=True)
    store = Store(tmp_path)
    for draft_id in ("a", "b"):
        finished(tmp_path, store, draft_id)
        draft_queue.add(store, draft_id)
    category, text = research_queue_monitor.queue_notice(s, 3)
    assert category == "q2-3-0"
    assert text.splitlines()[0] == (
        "Geo blog runway: 2 of 6 finished posts ready; 3 of 6 approved (Proposed) topics waiting."
    )
    assert "Research needs to add 3 more Proposed topics." in text
    draft_queue.mark(store, "a", draft_queue.NEEDS_FIX)
    assert "1 queued post(s) need a fix" in research_queue_monitor.queue_notice(s, 3)[1]


def test_queue_alert_silent_when_both_targets_met(tmp_path):
    s = settings(tmp_path, draft_queue_target=1, draft_queue_proposed_target=2)
    store = Store(tmp_path)
    finished(tmp_path, store, "a")
    draft_queue.add(store, "a")
    assert research_queue_monitor.queue_notice(s, 2) is None


# Test-channel previews


def card(settings_arg):
    from geo_blog.slack_app import review_blocks

    draft = {
        "front_matter": {"title": "T", "description": "D"},
        "report": {"word_count": 800},
        "topic": {"keyword": "k"},
        "preview_url": "https://x.vercel.app/blog/k/",
    }
    return json.dumps(review_blocks(draft, "d1", settings=settings_arg))


def test_queued_preview_has_no_approve_buttons(tmp_path):
    on = card(settings(tmp_path))
    assert "blog_approve" not in on and "Approve saves" not in on
    assert "publishes automatically on its scheduled Wednesday" in on
    off = card(settings(tmp_path, draft_queue_enabled=False))
    assert "blog_approve" in off and "blog_reject" in off


def test_low_topic_notice_is_silent_with_the_queue(tmp_path):
    from geo_blog.slack_app import low_queue_notice

    topic = {"queue_remaining_after_selection": 0}
    assert low_queue_notice(settings(tmp_path), Store(tmp_path), "none", topic) is None
