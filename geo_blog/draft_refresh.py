"""Bring a queued draft's website preview up to date before its Wednesday.

A pre-written draft may sit for weeks while other articles merge into the
website. Rebasing would conflict on the shared post registry, so the saved,
already-checked article is re-exported onto current main with its publish date,
then pushed over its own preview branch with an exact lease and re-verified.
No model calls are made and the article text is never changed here.
"""

from __future__ import annotations

import json
from typing import Any

from . import draft_queue
from .settings import Settings
from .store import Store


def refresh(settings: Settings, store: Store, draft_id: str, publish_day: str) -> dict[str, Any]:
    """Re-export, push and re-check one queued draft for publish_day; return its payload.

    Raises on any failure. A failure before the push restores the previous
    checked commit; an ambiguous push is kept for inspection, never retried.
    """
    from . import site_preview
    from .research_queue import live_paths
    from .site_export import export_post

    row = store.required(draft_id)
    payload: dict[str, Any] = json.loads(row["payload"])
    root = settings.storage_dir.resolve() / draft_id
    checkout = root / "website"
    receipt_path = root / "website-preview.json"
    saved = json.loads(receipt_path.read_text())
    old = str(payload.get("preview_commit") or "")
    if not old or saved.get("state") != "ready" or saved.get("preview_commit") != old:
        raise ValueError("Saved preview does not match the draft; inspect before refreshing")
    if site_preview.command(["git", "rev-parse", "HEAD"], checkout) != old or (
        site_preview.command(["git", "status", "--porcelain"], checkout)
    ):
        raise ValueError("Preview checkout changed after review; inspect before refreshing")
    branch = str(saved["branch"])
    site_preview.command(
        ["git", "fetch", "--depth", "1", "origin", settings.website_base_branch], checkout
    )
    base = site_preview.command(["git", "rev-parse", "FETCH_HEAD"], checkout)
    queued = draft_queue.get(store, draft_id)
    if queued and queued["refreshed_for"] == publish_day and queued["refreshed_base"] == base:
        return payload
    slug = str(payload["front_matter"]["slug"])
    if f"/blog/{slug}/" in live_paths():
        raise ValueError(f"/blog/{slug}/ is already live; this queued draft would duplicate it")
    log = root / "queue-refresh.json"
    log.write_text(json.dumps({"state": "rebuilding", "from": old, "base": base}))
    try:
        site_preview.command(["git", "reset", "--hard", "FETCH_HEAD"], checkout)
        paths = export_post(payload, checkout, publish_day)
        quality: dict[str, Any] = dict(saved.get("production_lighthouse") or {})
        if not settings.website_checks_remote:
            site_preview.command(["npm", "ci", "--ignore-scripts"], checkout)
            quality = site_preview.check_production_quality(checkout, slug)
        site_preview.command(["git", "add", "--", *paths], checkout)
        site_preview.command(
            ["git", "commit", "-m", f"feat(blog): refresh article for {publish_day}"], checkout
        )
        sha = site_preview.command(["git", "rev-parse", "HEAD"], checkout)
    except Exception:
        # Nothing left this machine yet: put the last checked version back.
        site_preview.command(["git", "reset", "--hard", old], checkout)
        # Drop a half-written export so the checkout is clean for the next attempt.
        site_preview.command(["git", "clean", "-fd"], checkout)
        log.write_text(json.dumps({"state": "restored", "from": old, "base": base}))
        raise
    log.write_text(json.dumps({"state": "pushing", "from": old, "to": sha, "base": base}))
    site_preview.command(
        [
            "git",
            "push",
            f"--force-with-lease=refs/heads/{branch}:{old}",
            "origin",
            f"HEAD:refs/heads/{branch}",
        ],
        checkout,
    )
    log.write_text(json.dumps({"state": "checking", "from": old, "to": sha, "base": base}))
    url = site_preview.deployment_url(checkout, sha)
    site_preview.require_ci_quality(checkout, sha)
    if settings.website_checks_remote:
        from .remote_quality import artifact_quality

        quality = artifact_quality(checkout, sha, slug)
    updates = {
        "preview_commit": sha,
        "ci_quality_commit": sha,
        "preview_url": url + "/blog/" + slug + "/",
        "production_lighthouse": quality,
        "refreshed_for": publish_day,
        "refreshed_base": base,
    }
    saved.update(updates)
    receipt_path.write_text(json.dumps(saved))
    payload.update(updates)
    store.update_payload(draft_id, payload)
    draft_queue.record_refresh(store, draft_id, publish_day, base)
    log.write_text(json.dumps({"state": "ready", "from": old, "to": sha, "base": base}))
    return payload
