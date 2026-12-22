"""Weekly discovery (Build Plan section 4, step 6): find companies posting AI-operations titles
on Greenhouse/Lever/Ashby via Google results (DataForSEO SERP API), then add new boards.

Every SERP result is stored in serp_snapshots (kept forever), so this also records which
companies Google shows for each title week by week.

Env: DATABASE_URL, DATAFORSEO_LOGIN, DATAFORSEO_PASSWORD
Cost: about $0.002 per query page; 30 queries x 2 pages = ~$0.12 per run.
"""
from __future__ import annotations

import os
import re
from datetime import date

import psycopg
import requests
from psycopg.types.json import Jsonb

from . import ats, db

TITLES = ['"ai operations"', '"ai ops" specialist', '"agent operator"', '"agent supervisor"',
          '"ai automation specialist"', '"ai agent specialist"', '"ai operations specialist"',
          '"ai operations manager"', '"ai operations engineer"', '"ai operations analyst"']
SITES = {"greenhouse": "job-boards.greenhouse.io", "ashby": "jobs.ashbyhq.com", "lever": "jobs.lever.co"}
SLUG_RX = {
    "greenhouse": re.compile(r"(?:job-boards|boards)\.greenhouse\.io\s*›\s*([a-z0-9_\-]+)", re.I),
    "ashby": re.compile(r"jobs\.ashbyhq\.com\s*›\s*([a-z0-9_\-.%]+)", re.I),
    "lever": re.compile(r"jobs\.lever\.co\s*›\s*([a-z0-9_\-]+)", re.I),
}
API = "https://api.dataforseo.com/v3/serp/google/organic/live/advanced"


def serp(keyword: str, auth) -> list[dict]:
    body = [{"keyword": keyword, "location_code": 2840, "language_code": "en", "depth": 20,
             "max_crawl_pages": 2, "resolve_goto_urls": False}]
    r = requests.post(API, json=body, auth=auth, timeout=120)
    r.raise_for_status()
    task = (r.json().get("tasks") or [{}])[0]
    res = (task.get("result") or [{}])[0] or {}
    return [i for i in (res.get("items") or []) if i.get("type") == "organic"]


def main():
    auth = (os.environ["DATAFORSEO_LOGIN"], os.environ["DATAFORSEO_PASSWORD"])
    today = date.today()
    found: dict[tuple[str, str], str] = {}
    with psycopg.connect(db.dsn()) as conn:
        for kind, site in SITES.items():
            for t in TITLES:
                kw = f"{t} site:{site}"
                try:
                    items = serp(kw, auth)
                except requests.RequestException as e:
                    print("SERP failed:", kw, e)
                    continue
                for it in items:
                    conn.execute("""insert into serp_snapshots (date, keyword, country, position, url, domain, title, item_type, raw)
                                    values (%s,%s,'us',%s,%s,%s,%s,'organic',%s)""",
                                 (today, kw, it.get("rank_absolute"), it.get("url"), it.get("domain"), it.get("title"),
                                  Jsonb({k: it.get(k) for k in ("breadcrumb", "description", "website_name")})))
                    m = SLUG_RX[kind].search(it.get("breadcrumb") or "")
                    if m:
                        found[(kind, m.group(1).lower())] = it.get("title") or ""
            conn.commit()

        known = {(a, s.lower()) for a, s in conn.execute("select ats_type, ats_slug from companies").fetchall()}
        new = [k for k in found if k not in known]
        session = requests.Session()
        added = 0
        for kind, slug in new:
            try:
                jobs = ats.fetch(kind, slug, session)
            except ats.FeedError:
                continue
            title = found[(kind, slug)]
            m = re.search(r"\bat (.+?)$|@ (.+?)(?: -|$)", title)
            name = (m.group(1) or m.group(2)).strip() if m else slug
            conn.execute("""insert into companies (name, ats_type, ats_slug, source) values (%s,%s,%s,'serp_discovery')
                            on conflict do nothing""", (name, kind, slug))
            added += 1
        conn.commit()
    print(f"{len(found)} boards seen in results, {len(new)} new, {added} added")


if __name__ == "__main__":
    main()
