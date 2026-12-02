# Geo weekly schedule

Verified against geo-blog's server crontab on November 25, 2026.
The host clock is UTC; Pacific and Central times below are what the code enforces.

## Weekly cycle

| When | Job | Result |
|---|---|---|
| Monday 17:00 UTC (09:00 PST / 10:00 PDT) | `python -m geo_blog.cli --env-file /var/lib/geo-blog/agent.env weekly --test` | Writes, edits, illustrates and previews the next approved topic, saves it in weekly-next.json and posts it only to the test channel. |
| Wednesday 09:00 America/Los_Angeles | `python -m geo_blog.scheduled_preview --production --env-file /var/lib/geo-blog/agent.env` | Publishes the staged draft automatically, or writes one first if nothing is staged. |

## Monday staging

It sends only to the test channel C0B02721MNK.
An existing reusable staged draft (ready, pending or approved) prevents a second draft.
Early staging never publishes and never advances the publication date.

## Wednesday publication

Cron fires at both 16:00 and 17:00 UTC on Wednesday; the Python gate runs only the one that is 09:00 Pacific, across daylight saving changes.
A dated receipt in storage/scheduled-production allows one attempt per Pacific date; an ambiguous run is never retried automatically.
The run refuses to start while the previous production review is unresolved; only published, rejected or unpublished count as resolved.
Chase reconfirmed on November 12, 2026 that Wednesday publication must not wait for Slack approval.
The exact checked version merges automatically through its website PR.
After merging, the agent waits up to 15 minutes for Vercel's Production deployment of that exact commit.
It then repeats the full live check (page, image, FAQ, sitemap) every 20 seconds for up to 30 attempts, because the new page can lag a successful deployment.
A page still failing after that stops as publication_needs_inspection and must be reconciled before retrying.
After verification it marks the research queue record Published and completes any Basecamp task.
The verified live link and Undo publication button go to C0C9NUA9BG9.
New Slack announcements are restricted to weekdays 09:00–17:00 America/Chicago; deferred announcements retain durable receipts.

## Alerts

Failures, advisory SEO findings and research queue warnings go only to C0B02721MNK.
Each Wednesday run checks the queue before and after; it warns when approved (Proposed) topics fall to RESEARCH_QUEUE_LOW_THRESHOLD, currently 2.

## Pre-written draft queue (built, not yet enabled)

Chase set this direction on December 2, 2026.
The blog keeps 6 finished posts ready, and research keeps 6 more topics Proposed.
Proposed counts as approval; there is no human approval step.
Everything below is inactive until Chase approves deployment and sets DRAFT_QUEUE_ENABLED=true.
While it is false, the single-slot schedule above runs unchanged.

| When | Job | Result with DRAFT_QUEUE_ENABLED=true |
|---|---|---|
| Mon, Tue, Thu, Fri 19:00 UTC | `python -m geo_blog.prewrite --env-file /var/lib/geo-blog/agent.env` | Writes at most one draft while fewer than DRAFT_QUEUE_TARGET (6) are ready. It uses the normal pipeline and test-channel thread, queues the draft and adds a Review note to its row. It never publishes. |
| Monday 17:00 UTC | `weekly --test` | Refreshes the oldest ready draft for the coming Wednesday. If the queue is empty, it writes one first. |
| Wednesday 09:00 Pacific | `scheduled_preview --production` | Publishes the oldest ready draft after refreshing it if main moved. If none is ready, it writes one first. |

Drafts stay in server storage (storage/<draft_id>/) with their checked website preview; the draft_queue table only orders them.
Queued rows stay at Status Review, with a "Pre-written …; preview …; queued #N, planned for about …" Review note.
Refresh re-exports the saved article onto current website main with the publish Wednesday as its date.
It pushes over the draft's own preview branch with an exact --force-with-lease, then re-verifies the Vercel preview and the exact-commit quality checks.
It makes no model calls and never edits the article text.
A refresh failure before the push restores the last checked commit.
A failed draft is parked as needs_fix with a private alert, and the next ready draft is used.
A draft rejected or failed in its playground thread drops out of the queue, and its slot is refilled.
The pre-write job keeps one receipt per Pacific date in storage/prewrite and never replays an ambiguous run.
With the queue enabled, the Wednesday alert reports both counts.
It fires when ready posts fall below DRAFT_QUEUE_TARGET, when Proposed topics fall below DRAFT_QUEUE_PROPOSED_TARGET (both 6), or when a draft needs a fix.

## Installation

Install deploy/geo-blog-production.cron only in geo-blog's own crontab, preserving any other Geo entries.
The systemd weekly timer stays disabled to avoid duplicate runs; it was confirmed disabled and inactive on November 25, 2026.
The Mac listener stays disabled.
