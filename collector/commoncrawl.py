"""Find every public Greenhouse / Lever / Ashby job board in the latest Common Crawl index.

Google `site:` searches only show ~10 results per query, so they find a few boards at a time.
Common Crawl's URL index lists every page it crawled on job-boards.greenhouse.io, jobs.lever.co
and jobs.ashbyhq.com, which gives us thousands of company board slugs for free.

Steps:
1. Ask the Common Crawl index (CDX API) for crawled URLs on each ATS host and pull the board slug
   out of each URL.
2. Check each new slug against the live public feed; keep boards that have at least one open job.
3. Write data/commoncrawl_boards.csv (all checked boards, with open jobs and title pre-filter hits)
   and add the live boards to `companies` with source "commoncrawl_<index>".

Usage: python -m collector.commoncrawl [--max-pages N] [--dry-run]
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import requests

from . import ats, db, rules

CDX = "https://index.commoncrawl.org"
UA = "aioperations-data/1.0 (job dataset research)"

# host pattern -> (ats_type, regex that pulls the slug from a URL)
_LANG = re.compile(r"^[a-z]{2}(-[A-Za-z]{2})?$")


def _workday(m):
    tenant, wd, path = m.group(1).lower(), m.group(2).lower(), [x for x in m.group(3).split("/") if x]
    if path and _LANG.match(path[0]):
        path = path[1:]
    if not path or path[0].lower() in ("wday", "job", "login", "favicon.ico", "robots.txt"):
        return None
    return f"{tenant}|{wd}|{path[0]}"


# host pattern -> (ats_type, regex on the URL, function from the match to the slug)
_lower = lambda m: m.group(1).lower()
_keep = lambda m: m.group(1)          # SmartRecruiters company ids keep their case
HOSTS = {
    "job-boards.greenhouse.io/*": ("greenhouse", re.compile(r"^https?://job-boards\.greenhouse\.io/([A-Za-z0-9_-]+)"), _lower),
    "boards.greenhouse.io/*": ("greenhouse", re.compile(r"^https?://boards\.greenhouse\.io/([A-Za-z0-9_-]+)"), _lower),
    "jobs.lever.co/*": ("lever", re.compile(r"^https?://jobs\.lever\.co/([A-Za-z0-9_.-]+)"), _lower),
    "jobs.ashbyhq.com/*": ("ashby", re.compile(r"^https?://jobs\.ashbyhq\.com/([A-Za-z0-9_.%-]+)"), _lower),
    "jobs.smartrecruiters.com/*": ("smartrecruiters", re.compile(r"^https?://jobs\.smartrecruiters\.com/([A-Za-z0-9_-]+)"), _keep),
    "careers.smartrecruiters.com/*": ("smartrecruiters", re.compile(r"^https?://careers\.smartrecruiters\.com/([A-Za-z0-9_-]+)"), _keep),
    "apply.workable.com/*": ("workable", re.compile(r"^https?://apply\.workable\.com/([A-Za-z0-9_-]+)"), _lower),
    "*.recruitee.com": ("recruitee", re.compile(r"^https?://([a-z0-9-]+)\.recruitee\.com"), _lower),
    "*.myworkdayjobs.com": ("workday", re.compile(r"^https?://([A-Za-z0-9-]+)\.(wd\d+)\.myworkdayjobs\.com(/[^?#]*)"), _workday),
}
# path words that are not company slugs
NOT_SLUGS = {"embed", "jobs", "job", "api", "v1", "static", "assets", "favicon.ico", "robots.txt",
             "sitemap.xml", "careers", "search", "privacy", "_next", "static-assets", "posting-api"}

OUT_CSV = "data/commoncrawl_boards.csv"


LAST_ERROR = {"msg": ""}


def get(session: requests.Session, url: str, params: dict, tries: int = 5):
    for i in range(tries):
        try:
            r = session.get(url, params=params, headers={"User-Agent": UA}, timeout=120)
            if r.status_code == 200:
                return r
            LAST_ERROR["msg"] = f"HTTP {r.status_code} {r.text[:120]!r}"
            if r.status_code == 404:
                return None
        except requests.RequestException as e:
            LAST_ERROR["msg"] = f"{e.__class__.__name__}: {str(e)[:120]}"
        time.sleep(5 * (i + 1))   # CDX server is rate limited; back off
    return None


def latest_index(session) -> str:
    r = get(session, f"{CDX}/collinfo.json", {})
    if r is None:
        sys.exit("Common Crawl index list not reachable")
    return r.json()[0]["id"]          # newest first, e.g. CC-MAIN-2026-47


def slugs_from_index(session, index: str, pattern: str, rx, make, max_pages: int) -> set[str]:
    found = _slugs_from_index(session, index, {"url": pattern}, pattern, rx, make, max_pages)
    if not found and pattern.startswith("*."):
        # Some CDX servers refuse the "*.host" form; the same query as a domain match.
        found = _slugs_from_index(session, index, {"url": pattern[2:], "matchType": "domain"},
                                  pattern[2:] + " (domain)", rx, make, max_pages)
    return found


def _slugs_from_index(session, index: str, q: dict, pattern: str, rx, make, max_pages: int) -> set[str]:
    api = f"{CDX}/{index}-index"
    # pageSize=1 keeps each CDX request small; big hosts (jobs.lever.co) time out with the default size
    r = get(session, api, {**q, "showNumPages": "true", "output": "json", "pageSize": 1})
    pages = max_pages                      # unknown page count: walk until pages run out
    if r is not None:
        try:
            pages = int(r.json().get("pages", max_pages))
        except (ValueError, AttributeError):
            try:
                pages = int(r.text.strip())
            except ValueError:
                pass
    pages = min(pages, max_pages)
    found: set[str] = set()
    misses = 0
    for page in range(pages):
        r = get(session, api, {**q, "output": "json", "fl": "url", "page": page, "pageSize": 1})
        if r is None:
            misses += 1
            print(f"  {pattern} page {page + 1}: no answer ({LAST_ERROR['msg']})", flush=True)
            if misses >= 3:
                break
            continue
        misses = 0
        for line in r.text.splitlines():
            try:
                url = json.loads(line)["url"]
            except (ValueError, KeyError):
                continue
            m = rx.match(url)
            if m:
                slug = make(m)
                slug = requests.utils.unquote(slug).strip() if slug else None
                if slug and slug.lower() not in NOT_SLUGS and not slug.isdigit() and slug.lower() not in ("www", "api", "app", "careers"):
                    found.add(slug)
        print(f"  {pattern} page {page + 1}/{pages}: {len(found)} slugs so far", flush=True)
    return found


def workday_probe(slug: str, session) -> dict:
    """Cheap liveness check for Workday: one search call instead of the full title-family search."""
    tenant, wd, site = slug.split("|")
    try:
        data = ats._get(f"https://{tenant}.{wd}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs", session,
                        {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": "AI"})
        total = int(data.get("total") or 0)
        hits = sum(1 for j in data.get("jobPostings") or [] if rules.prefilter(j.get("title") or ""))
        return {"ats_type": "workday", "ats_slug": slug, "open_jobs": total, "prefilter_hits": hits, "live": True}
    except (ats.FeedError, ValueError):
        return {"ats_type": "workday", "ats_slug": slug, "open_jobs": 0, "prefilter_hits": 0, "live": False}


def check(kind: str, slug: str, session) -> dict:
    if kind == "workday":
        return workday_probe(slug, session)
    jobs = None
    for attempt in range(2):               # one retry: a rate-limited answer is not a dead board
        try:
            jobs = ats.fetch(kind, slug, session)
            break
        except ats.FeedError:
            time.sleep(3)
    if jobs is None:
        return {"ats_type": kind, "ats_slug": slug, "open_jobs": 0, "prefilter_hits": 0, "live": False}
    hits = sum(1 for p in jobs if rules.prefilter(p.title))
    return {"ats_type": kind, "ats_slug": slug, "open_jobs": len(jobs), "prefilter_hits": hits, "live": len(jobs) > 0}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-pages", type=int, default=150, help="CDX pages per host pattern (pageSize=1)")
    ap.add_argument("--only", help="comma list of ATS types to search, e.g. workday,smartrecruiters")
    ap.add_argument("--dry-run", action="store_true", help="find and check slugs, do not write the database")
    args = ap.parse_args()

    session = requests.Session()
    index = latest_index(session)
    print("Common Crawl index:", index)

    candidates: set[tuple[str, str]] = set()
    for pattern, (kind, rx, make) in HOSTS.items():
        if args.only and kind not in args.only.split(","):
            continue
        for slug in slugs_from_index(session, index, pattern, rx, make, args.max_pages):
            candidates.add((kind, slug))
    print(f"{len(candidates)} distinct (ats, slug) pairs in the index")

    known: set[tuple[str, str]] = set()
    dsn = None
    if os.environ.get("DATABASE_URL") or os.environ.get("SUPABASE_DB_PASSWORD"):
        dsn = db.dsn()
        import psycopg
        with psycopg.connect(dsn) as conn:
            known = {(a, s.lower()) for a, s in conn.execute("select ats_type, ats_slug from companies")}
    # Board names are not case sensitive: "Careers" and "careers" are one board (229 were tracked twice until Dec 22).
    fresh: dict[tuple[str, str], str] = {}
    for kind, slug in sorted(candidates):
        if (kind, slug.lower()) not in known:
            fresh.setdefault((kind, slug.lower()), slug)
    todo = [(kind, slug) for (kind, _), slug in fresh.items()]
    print(f"{len(todo)} not yet tracked; checking live feeds")

    # Save live boards as they are found (every 200 checks), so a timeout never loses a whole run.
    results: list[dict] = []
    saver = None
    if dsn and not args.dry_run:
        import psycopg
        saver = psycopg.connect(dsn, autocommit=True)

    def save(batch):
        if saver is None:
            return
        for r in batch:
            if r["live"]:
                saver.execute("""insert into companies (name, ats_type, ats_slug, source)
                                 values (%s, %s, %s, %s)
                                 on conflict do nothing""",
                              (r["ats_slug"], r["ats_type"], r["ats_slug"], f"commoncrawl_{index}"))

    with ThreadPoolExecutor(max_workers=32) as ex:
        batch = []
        for r in ex.map(lambda ks: check(ks[0], ks[1], session), todo):
            results.append(r)
            batch.append(r)
            if len(batch) >= 200:
                save(batch)
                print(f"  checked {len(results)}/{len(todo)}", flush=True)
                batch = []
        save(batch)
    live = [r for r in results if r["live"]]
    print(f"{len(live)} live boards with open jobs; {sum(r['prefilter_hits'] for r in live)} title pre-filter hits "
          f"at {sum(1 for r in live if r['prefilter_hits'])} companies")

    # The board list only grows: rows from earlier runs stay unless this run checked the same board again.
    os.makedirs("data", exist_ok=True)
    rows: dict[tuple[str, str], dict] = {}
    if os.path.exists(OUT_CSV):
        with open(OUT_CSV, newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                rows[(r["ats_type"], r["ats_slug"])] = r
    for r in results:
        rows[(r["ats_type"], r["ats_slug"])] = {**r, "index": index}
    with open(OUT_CSV, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["ats_type", "ats_slug", "open_jobs", "prefilter_hits", "live", "index"])
        w.writeheader()
        for r in sorted(rows.values(), key=lambda r: (-int(r["prefilter_hits"] or 0), -int(r["open_jobs"] or 0))):
            w.writerow(r)

    if saver is not None:
        n = saver.execute("select count(*) from companies where active").fetchone()[0]
        saver.close()
        print(f"companies table now has {n} active companies")


if __name__ == "__main__":
    main()
