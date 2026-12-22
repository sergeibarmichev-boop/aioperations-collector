"""Nightly watchdog (Dec 20 2026 work order, A3): a day without a snapshot must be impossible to miss.

  python -m collector.watchdog check   (09:00 UTC) if today's collector run has not finished and none is
                                       running, start nightly-collector once more; log it in pipeline_events.
                                       If the collector is done but today's daily_stats are missing, start history.
  python -m collector.watchdog final   (13:00 UTC) if there is still no finished run today, log it for the
                                       weekly report (pipeline_events). It does not fail the workflow: problems
                                       go to the report, not to email.

Env: SUPABASE_DB_PASSWORD (or DATABASE_URL), GITHUB_TOKEN + GITHUB_REPOSITORY (set by Actions).
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone

import psycopg
import requests
from psycopg.types.json import Jsonb

from . import db

API = "https://api.github.com"
TODAY_UTC = "date_trunc('day', now() at time zone 'utc') at time zone 'utc'"


def gh(method: str, path: str, **kw):
    r = requests.request(method, f"{API}/repos/{os.environ['GITHUB_REPOSITORY']}{path}", timeout=30,
                         headers={"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
                                  "Accept": "application/vnd.github+json"}, **kw)
    r.raise_for_status()
    return r.json() if r.content else None


def collector_active() -> bool:
    """A nightly-collector run that is queued or running right now (a late schedule, a hand run)."""
    for status in ("in_progress", "queued", "waiting", "pending"):
        runs = gh("GET", f"/actions/workflows/nightly.yml/runs?status={status}&per_page=5")
        if runs and runs.get("total_count"):
            return True
    return False


def dispatch(workflow: str, inputs: dict | None = None):
    gh("POST", f"/actions/workflows/{workflow}/dispatches", json={"ref": "main", "inputs": inputs or {}})


def log(cur, kind: str, detail: dict):
    cur.execute("insert into pipeline_events (kind, day, detail) values (%s, (now() at time zone 'utc')::date, %s)",
                (kind, Jsonb(detail)))
    print(f"{kind}: {detail}")


# GitHub turns off scheduled workflows in a public repo after 60 days without repository activity.
# Re-enabling them through the API each day counts as activity and keeps the nightly schedule alive.
SCHEDULED = ("nightly.yml", "watchdog.yml", "archival.yml", "commoncrawl.yml", "report.yml", "weekly-email.yml")


def keep_schedules_alive():
    for wf in SCHEDULED:
        try:
            gh("PUT", f"/actions/workflows/{wf}/enable")
        except Exception as e:   # a missing or renamed workflow must not stop the watchdog
            print(f"keepalive: {wf}: {e}")


def main(mode: str) -> int:
    if mode == "check":
        keep_schedules_alive()
    with psycopg.connect(db.dsn(), autocommit=True) as conn:
        cur = conn.cursor()
        cur.execute(f"""select id, started_at, finished_at, companies_ok, companies_failed from collector_runs
                        where started_at >= {TODAY_UTC} order by id desc""")
        runs = cur.fetchall()
        done = [r for r in runs if r[2] is not None and (r[3] or 0) > 0]
        if done:
            r = done[0]
            print(f"ok: run {r[0]} finished {r[2]:%H:%M} UTC, {r[3]} boards read, {r[4]} failed")
            cur.execute("select count(*) from daily_stats where date = (now() at time zone 'utc')::date")
            if cur.fetchone()[0] == 0 and mode == "check":
                dispatch("history.yml")
                log(cur, "history_rerun_started", {"run_id": r[0]})
            return 0

        detail = {"runs_today": [{"id": r[0], "started": r[1].isoformat(), "finished": r[2] and r[2].isoformat(),
                                  "boards_ok": r[3]} for r in runs]}
        if mode == "final":
            # recorded for the weekly report (pipeline_events); not a red run, so no email to Sam's inbox
            log(cur, "nightly_still_missing", detail)
            print("::warning::No finished collector run today (UTC). The day has no snapshot yet.")
            return 0
        if collector_active():
            log(cur, "nightly_late", detail)     # running or queued: let it finish, the 13:00 check confirms
            return 0
        dispatch("nightly.yml")
        log(cur, "nightly_rerun_started", detail)
        return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "check"))
