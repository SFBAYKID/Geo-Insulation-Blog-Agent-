"""Weekday job that keeps the queue of finished drafts topped up.

Each run writes at most one draft, using the normal pipeline (claim, write,
image, checked website preview, playground thread), and queues it. It never
arms or publishes anything. Wednesdays are left to the publishing run.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import logging
import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from . import draft_queue
from .settings import Settings
from .store import Store

ZONE = ZoneInfo("America/Los_Angeles")


def run(settings: Settings, store: Store, *, now: datetime | None = None) -> dict[str, Any]:
    """Write one queued draft if the queue is short; one attempt per Pacific date."""
    if not settings.draft_queue_enabled:
        return {"status": "disabled"}
    current = (now or datetime.now(ZONE)).astimezone(ZONE)
    if current.weekday() == 2:
        return {"status": "publishing_day"}
    with (settings.storage_dir / "weekly.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"status": "busy"}
        draft_queue.migrate_staged(settings, store)
        ready = draft_queue.ready_ids(store)
        if len(ready) >= settings.draft_queue_target:
            return {"status": "full", "ready": len(ready)}
        day = current.date().isoformat()
        folder = settings.storage_dir / "prewrite"
        folder.mkdir(parents=True, exist_ok=True)
        receipt = folder / (day + ".json")
        if receipt.exists():
            return {"status": "already_attempted", "receipt": str(receipt)}
        # Persist before paid or external work; an ambiguous run is never replayed.
        receipt.write_text(json.dumps({"status": "running"}))
        try:
            result = _write_one(settings, store, day, len(ready), current)
        except Exception as exc:
            from .weekly import private_alert

            result = {"status": "needs_inspection", "error": type(exc).__name__}
            private_alert(
                settings,
                f"Pre-writing a queued blog failed ({type(exc).__name__}). "
                "Nothing was published. Ask the blog agent to inspect the saved run.",
            )
        receipt.write_text(json.dumps(result, indent=2))
        return result


def _write_one(
    settings: Settings, store: Store, day: str, ready: int, current: datetime
) -> dict[str, Any]:
    from .cli import run_daily
    from .research_queue_monitor import proposed_count

    if settings.blog_queue_source == "research" and proposed_count(settings) == 0:
        # The Wednesday queue alert reports this; no daily empty-queue notices.
        return {"status": "no_topic", "ready": ready}
    # The reviewer's Basecamp notice waits for the real production share.
    test_settings = settings.model_copy(update={"basecamp_draft_ready_enabled": False})
    draft_id = run_daily(test_settings, store, send=True, request_key="prewrite:" + day)
    if not draft_id:
        return {"status": "no_topic", "ready": ready}
    topic = json.loads((settings.storage_dir / draft_id / "topic.json").read_text())
    draft_queue.add(store, str(draft_id), str(topic.get("research_record_id") or ""))
    position = ready + 1
    # The head publishes the coming Wednesday; each later draft one week after.
    planned = draft_queue.next_wednesday(current.date()) + timedelta(days=7 * (position - 1))
    result: dict[str, Any] = {
        "status": "queued",
        "draft_id": draft_id,
        "position": position,
        "planned_for": planned.isoformat(),
    }
    row = store.required(str(draft_id))
    preview = json.loads(row["payload"]).get("preview_url", "") if row.get("payload") else ""
    try:
        from .research_lifecycle import add_review_note

        add_review_note(
            settings,
            topic,
            f"Pre-written {day}; preview {preview}; queued #{position}, "
            f"planned for about {planned.isoformat()}.",
        )
    except Exception as exc:
        logging.error("Queued draft note needs inspection: %s", type(exc).__name__)
        result["note_error"] = type(exc).__name__
    return result


def main() -> None:
    """Load only Geo's explicit runtime env file for cron invocation."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    logging.basicConfig(level=logging.INFO)
    options: dict[str, Any] = {"_env_file": args.env_file}
    settings = Settings(**options)
    # Cron does not source EnvironmentFile; gh and its Git helper need the Geo token.
    if settings.github_token.get_secret_value():
        os.environ["GH_TOKEN"] = settings.github_token.get_secret_value()
    print(json.dumps(run(settings, Store(settings.storage_dir))))


if __name__ == "__main__":
    main()
