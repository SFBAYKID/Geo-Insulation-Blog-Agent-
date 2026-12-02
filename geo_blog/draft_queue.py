"""Durable queue of finished, previewed drafts waiting for their Wednesday.

Drafts live in server storage beside their checked website preview; this table
only orders them. The oldest ready draft publishes first. A draft whose refresh
fails is parked as needs_fix so the queue can move on without losing evidence.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from typing import Any

from .settings import Settings
from .store import Store

READY = "ready"
NEEDS_FIX = "needs_fix"
ARMED = "armed"
DROPPED = "dropped"
STATES = {READY, NEEDS_FIX, ARMED, DROPPED}


def _init(store: Store) -> None:
    with store.db() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS draft_queue (
            draft_id TEXT PRIMARY KEY, record_id TEXT, written_at TEXT NOT NULL,
            state TEXT NOT NULL, refreshed_for TEXT, refreshed_base TEXT, error TEXT)""")


def add(store: Store, draft_id: str, record_id: str = "") -> None:
    """Queue a finished draft once; re-adding an existing draft changes nothing."""
    _init(store)
    with store.db() as db:
        db.execute(
            "INSERT OR IGNORE INTO draft_queue(draft_id,record_id,written_at,state) "
            "VALUES(?,?,?,?)",
            (draft_id, record_id, datetime.now(timezone.utc).isoformat(), READY),
        )


def entries(store: Store, state: str | None = None) -> list[dict[str, Any]]:
    """Return queue rows oldest first, optionally limited to one state."""
    _init(store)
    with store.db() as db:
        if state is None:
            rows = db.execute("SELECT * FROM draft_queue ORDER BY written_at, draft_id")
        else:
            rows = db.execute(
                "SELECT * FROM draft_queue WHERE state=? ORDER BY written_at, draft_id", (state,)
            )
        return [dict(row) for row in rows]


def get(store: Store, draft_id: str) -> dict[str, Any] | None:
    """Read one queue row, or None if the draft was never queued."""
    _init(store)
    with store.db() as db:
        row = db.execute("SELECT * FROM draft_queue WHERE draft_id=?", (draft_id,)).fetchone()
        return dict(row) if row else None


def mark(store: Store, draft_id: str, state: str, error: str = "") -> None:
    """Move a queued draft to a new state, keeping the last error for inspection."""
    if state not in STATES:
        raise ValueError("Unknown draft queue state")
    _init(store)
    with store.db() as db:
        if not db.execute(
            "UPDATE draft_queue SET state=?,error=? WHERE draft_id=?",
            (state, error or None, draft_id),
        ).rowcount:
            raise ValueError("Draft is not queued")


def record_refresh(store: Store, draft_id: str, publish_day: str, base_sha: str) -> None:
    """Remember which Wednesday and website main a draft was last refreshed against."""
    _init(store)
    with store.db() as db:
        db.execute(
            "UPDATE draft_queue SET refreshed_for=?,refreshed_base=?,state=?,error=NULL "
            "WHERE draft_id=?",
            (publish_day, base_sha, READY, draft_id),
        )


def ready_ids(store: Store) -> list[str]:
    """Ready drafts that are still reusable in the draft store, oldest first.

    A draft rejected or failed elsewhere (for example in its playground thread)
    is dropped from the queue here so its slot is refilled.
    """
    from .weekly import REUSABLE_DRAFT_STATES

    result = []
    for row in entries(store, READY):
        draft = store.get(row["draft_id"])
        if draft and draft["status"] in REUSABLE_DRAFT_STATES and draft.get("payload"):
            result.append(row["draft_id"])
        else:
            mark(store, row["draft_id"], DROPPED, "draft no longer reusable")
    return result


def next_wednesday(today: date) -> date:
    """The coming Wednesday; today counts when today is Wednesday."""
    return today + timedelta(days=(2 - today.weekday()) % 7)


def migrate_staged(settings: Settings, store: Store) -> None:
    """Move a draft staged by the single-slot flow into the queue exactly once."""
    from .weekly import staged_path

    path = staged_path(settings)
    if not path.exists():
        return
    draft_id = str(json.loads(path.read_text())["draft_id"])
    row = store.get(draft_id)
    if row and row.get("payload"):
        record = json.loads(row["payload"]).get("topic", {}).get("research_record_id", "")
        add(store, draft_id, str(record or ""))
    path.unlink()
