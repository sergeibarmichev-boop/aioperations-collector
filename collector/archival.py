"""Archival backfill from Common Crawl (Dec 20 2026 work order, C7): AI operations hiring before Dec 19 2026.

What the probes found (Dec 20 2026, collector/archival_probe.py):
- The Wayback Machine has board pages only for big, famous boards (Anthropic, Scale, Palantir), none for the
  small and mid companies where most AI operations jobs are (Sierra, Decagon, Harvey: zero captures).
- Common Crawl's URL index holds ~60,000 Workday job-page URLs per monthly crawl, and Workday (like
  SmartRecruiters) puts the job title in the URL: .../job/<location>/<Title-Words>_<REQ-ID>. So the index
  alone, with no page downloads, gives job titles from large employers going back years.

This module reads, for each Common Crawl crawl since 2023, every Workday and SmartRecruiters job URL in the
index, pulls the title out of the URL and applies the same title pre-filter as the nightly collector.
It stores:
- archival_crawl_stats: per crawl and ATS, how many job URLs, how many with a title, how many family titles
  (the denominator: crawl sizes vary a lot, so only shares are comparable between crawls);
- archival_jobs: every family-title URL (tenant, title, req id, capture date), flagged partial_coverage.

Published only as an "archival estimate" with the coverage stated. Resumable: a crawl+ATS already done
is skipped. Usage: python -m collector.archival [--crawls N] [--since 2023]
"""
from __future__ import annotations

import argparse
import json
import re
import time
from datetime import datetime

import psycopg
import requests

from . import db, rules

CDX = "https://index.commoncrawl.org"
UA = "aioperations-data/1.0 (job dataset research; archival backfill)"

SOURCES = {
    "workday": ("*.myworkdayjobs.com",
                re.compile(r"^https?://([a-z0-9-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([^/]+)/job/[^/]+/"
                           r"([^/?#]+?)_([A-Za-z0-9-]+)(?:[/?#]|$)")),
    "smartrecruiters": ("jobs.smartrecruiters.com/*",
                        re.compile(r"^https?://jobs\.smartrecruiters\.com/([^/]+)/(\d+)-([a-z0-9-]+)")),
}

DDL = """
set lock_timeout = '5s';
create table if not exists archival_crawl_stats (
  crawl text not null, ats text not null, pages int, pages_read int, urls int, with_title int,
  distinct_jobs int, family_jobs int, finished_at timestamptz, primary key (crawl, ats));
create table if not exists archival_jobs (
  id bigserial primary key, archive_source text not null, crawl text not null, capture_date date,
  ats text not null, tenant text, site text, req_id text, title text not null, url text not null,
  prefilter_hit text, partial_coverage boolean not null default true, found_at timestamptz not null default now(),
  unique (crawl, url));
alter table archival_crawl_stats enable row level security;
alter table archival_jobs enable row level security;
"""


def get(session, params, index, tries=6):
    for i in range(tries):
        try:
            r = session.get(f"{CDX}/{index}-index", params=params, timeout=120)
            if r.status_code == 200:
                return r
            if r.status_code == 404:
                return None
        except requests.RequestException:
            pass
        time.sleep(5 * (i + 1))   # the CDX server is rate limited and flaky; back off
    return None


def parse(ats, url):
    m = SOURCES[ats][1].match(url)
    if not m:
        return None
    if ats == "workday":
        tenant, wd, site, slug, req = m.groups()
        return {"tenant": tenant, "site": site, "req_id": req,
                "title": requests.utils.unquote(slug).replace("-", " ").strip()}
    company, jid, slug = m.groups()
    return {"tenant": company, "site": None, "req_id": jid, "title": slug.replace("-", " ").strip()}


def do_crawl(conn, session, crawl: str, ats: str, deadline: float):
    pattern = SOURCES[ats][0]
    q = {"url": pattern, "output": "json", "fl": "url,timestamp,status", "pageSize": 1}
    r = get(session, {**q, "showNumPages": "true"}, crawl)
    try:
        pages = int(json.loads(r.text).get("pages")) if r is not None else None
    except (ValueError, AttributeError, TypeError):
        pages = None
    if not pages:
        print(f"  {crawl} {ats}: page count unavailable, skipping for now")
        return
    urls = with_title = read = 0
    seen: dict[str, tuple] = {}
    for page in range(pages):
        if time.monotonic() > deadline:   # stop cleanly before the job's time limit; the crawl is retried later
            print(f"  {crawl} {ats}: time budget used, stopping at page {page}/{pages}")
            break
        r = get(session, {**q, "page": page}, crawl)
        if r is None:
            continue
        read += 1
        for line in r.text.splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            urls += 1
            if row.get("status") not in (None, "200"):
                continue
            p = parse(ats, row["url"])
            if not p:
                continue
            with_title += 1
            key = f"{p['tenant']}|{p['req_id']}"
            if key not in seen:
                seen[key] = (row["url"], row.get("timestamp"), p)
        time.sleep(0.5)
    family = 0
    with conn.cursor() as cur:
        for url, ts, p in seen.values():
            hit = rules.prefilter(p["title"])
            if not hit:
                continue
            family += 1
            cur.execute("""insert into archival_jobs (archive_source, crawl, capture_date, ats, tenant, site, req_id,
                             title, url, prefilter_hit) values ('commoncrawl', %s, %s, %s, %s, %s, %s, %s, %s, %s)
                           on conflict (crawl, url) do nothing""",
                        (crawl, datetime.strptime(ts[:8], "%Y%m%d").date() if ts else None, ats, p["tenant"],
                         p["site"], p["req_id"], p["title"], url, hit))
        # a crawl is finished only when every page answered; otherwise it is retried next time
        cur.execute("""insert into archival_crawl_stats (crawl, ats, pages, pages_read, urls, with_title, distinct_jobs,
                         family_jobs, finished_at) values (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                       on conflict (crawl, ats) do update set pages = excluded.pages, pages_read = excluded.pages_read,
                         urls = excluded.urls, with_title = excluded.with_title, distinct_jobs = excluded.distinct_jobs,
                         family_jobs = excluded.family_jobs, finished_at = excluded.finished_at""",
                    (crawl, ats, pages, read, urls, with_title, len(seen), family,
                     datetime.utcnow() if read == pages else None))
    conn.commit()
    print(f"  {crawl} {ats}: pages {read}/{pages}, urls {urls}, titled {with_title}, distinct jobs {len(seen)}, "
          f"family {family}", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--crawls", type=int, default=6, help="crawl+ATS pairs to process this run")
    ap.add_argument("--since", default="2023")
    ap.add_argument("--max-minutes", type=float, default=38, help="stop cleanly after this long (job limit is 45)")
    args = ap.parse_args()
    session = requests.Session()
    session.headers["User-Agent"] = UA
    crawls = [c["id"] for c in session.get(f"{CDX}/collinfo.json", timeout=60).json()]
    crawls = [c for c in crawls if c.split("-")[2] >= args.since]          # CC-MAIN-YYYY-WW
    with psycopg.connect(db.dsn()) as conn:
        conn.execute(DDL)
        conn.commit()
        done = {(c, a) for c, a in conn.execute("select crawl, ats from archival_crawl_stats where finished_at is not null")}
        todo = [(c, a) for c in crawls for a in SOURCES if (c, a) not in done]
        print(f"{len(crawls)} crawls since {args.since}; {len(todo)} crawl+ATS pairs left; doing {args.crawls}")
        deadline = time.monotonic() + args.max_minutes * 60
        for crawl, ats in todo[: args.crawls]:
            if time.monotonic() > deadline:
                break
            do_crawl(conn, session, crawl, ats, deadline)


if __name__ == "__main__":
    main()
