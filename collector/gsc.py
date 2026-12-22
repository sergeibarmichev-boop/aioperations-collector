"""Pull Search Console data for aioperations.io into search_metrics (Build Plan: weekly GSC export).

One row per date x query x page x country x device. Re-pulling a day overwrites it with the
latest numbers (Search Console revises the last ~3 days). First run backfills 16 months.

Auth: Application Default Credentials. In GitHub Actions these come from
google-github-actions/auth (Workload Identity Federation, no key file); the service account
must be a user on the Search Console property.

Usage: python -m collector.gsc [--days 10] [--backfill]
"""
from __future__ import annotations

import argparse
from datetime import date, timedelta

import google.auth
import psycopg
from google.auth.transport.requests import AuthorizedSession

from . import db

SITE = "sc-domain:aioperations.io"
API = "https://searchconsole.googleapis.com/webmasters/v3/sites/{site}/searchAnalytics/query"
DIMENSIONS = ["date", "query", "page", "country", "device"]


def pull(session: AuthorizedSession, start: date, end: date):
    url = API.format(site=SITE.replace(":", "%3A"))
    row_start = 0
    while True:
        body = {"startDate": start.isoformat(), "endDate": end.isoformat(), "dimensions": DIMENSIONS,
                "rowLimit": 25000, "startRow": row_start, "dataState": "all"}
        r = session.post(url, json=body, timeout=120)
        r.raise_for_status()
        rows = r.json().get("rows", [])
        yield from rows
        if len(rows) < 25000:
            break
        row_start += len(rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=10, help="re-pull this many recent days")
    ap.add_argument("--backfill", action="store_true", help="pull the full 16 months")
    args = ap.parse_args()

    creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/webmasters.readonly"])
    session = AuthorizedSession(creds)
    end = date.today()
    start = end - timedelta(days=486 if args.backfill else args.days)

    n = 0
    with psycopg.connect(db.dsn()) as conn:
        # month by month keeps each request well under the API's row limits
        cur = start
        while cur <= end:
            stop = min(end, (cur.replace(day=1) + timedelta(days=32)).replace(day=1) - timedelta(days=1))
            for row in pull(session, cur, stop):
                d, q, page, country, device = row["keys"]
                conn.execute("""insert into search_metrics (date, query, page, country, device, impressions, clicks, ctr, position)
                                values (%s,%s,%s,%s,%s,%s,%s,%s,%s)
                                on conflict (date, query, page, country, device) do update set
                                  impressions = excluded.impressions, clicks = excluded.clicks, ctr = excluded.ctr,
                                  position = excluded.position, pulled_at = now()""",
                             (d, q, page, country, device.lower(), row.get("impressions"), row.get("clicks"),
                              row.get("ctr"), row.get("position")))
                n += 1
            conn.commit()
            cur = stop + timedelta(days=1)
        total = conn.execute("select count(*), min(date), max(date) from search_metrics").fetchone()
    print(f"upserted {n} rows {start}..{end}; search_metrics now {total[0]} rows, {total[1]}..{total[2]}")


if __name__ == "__main__":
    main()
