"""Give companies a proper display name (and domain where we can) instead of the raw ATS slug.

Boards added from Common Crawl are stored with name = ats_slug ("careportalinc", "trm-labs", or an
Ashby UUID). This fills the real name:
- Greenhouse: the board API returns the company name; a job's absolute_url gives the careers domain
  when the company hosts its own careers page.
- Ashby and Lever: the public board page's <title> carries the company name.
Only rows whose name still equals the slug are touched, so hand-entered names are never overwritten.

Usage: python -m collector.names [--limit N]
"""
from __future__ import annotations

import argparse
import html
import re
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

import psycopg
import requests

from . import db
from .ats import UA

TIMEOUT = 20
DEBUG = False
ATS_HOSTS = ("greenhouse.io", "lever.co", "ashbyhq.com")
TITLE_RX = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
APPDATA_RX = re.compile(r'"organization"\s*:\s*\{[^{}]*?"name"\s*:\s*"([^"]+)"')
OG_RX = re.compile(r'<meta[^>]+property=["\']og:site_name["\'][^>]+content=["\']([^"\']+)', re.I)
TRIM_RX = re.compile(r"\s*(?:[-|–—:]\s*)?(?:jobs|careers|job board|current openings|open positions)(?:\s+(?:at|@)\s*)?\s*$", re.I)
BAD_NAMES = {"jobs", "careers", "ashby", "lever", "greenhouse", "workday", "recruitee", "careers homepage",
             "homepage", "home", "careers page", "career site", "job openings", "search for jobs", "workable"}
LEGAL_RX = re.compile(r",?\s+(?:inc\.?|llc|l\.l\.c\.|ltd\.?|corp\.?|corporation|co\.|plc|gmbh|n\.a\.)\s*$", re.I)
LEAD_RX = re.compile(r"^\s*(?:jobs|careers|current openings)\s+(?:at|@)\s+", re.I)


def clean(name: str | None) -> str | None:
    if not name:
        return None
    name = html.unescape(name).strip()
    name = LEAD_RX.sub("", name)
    name = TRIM_RX.sub("", name).strip(" -|–—:")
    if not name or name.lower() in BAD_NAMES or "|" in name:
        return None
    return name[:120]


def drop_entity_number(name: str | None, slug: str) -> str | None:
    """Workday employers often name the legal entity: "9107 Verizon Corp Rsrcs Group" -> "Verizon Corp Rsrcs Group".
    A number that belongs to the company ("2020 Companies", tenant 2020companies) stays."""
    if not name or slug[:1].isdigit():
        return name
    return re.sub(r"^\s*\d[\d-]*\s+(?:-\s+)?(?=\S)", "", name)


def own_domain(url: str | None) -> str | None:
    host = (urlparse(url or "").hostname or "").lower()
    if not host or any(host.endswith(h) for h in ATS_HOSTS):
        return None
    return host.removeprefix("www.").removeprefix("careers.").removeprefix("jobs.")


def get(s: requests.Session, url: str):
    """GET with backoff on rate limits (429/5xx)."""
    r = None
    for wait in (0, 5, 15, 40):
        if wait:
            time.sleep(wait)
        r = s.get(url, headers={"User-Agent": UA}, timeout=TIMEOUT)
        if r.status_code not in (429, 500, 502, 503, 504):
            break
    return r


def post(s: requests.Session, url: str, body: dict):
    r = None
    for wait in (0, 5, 15, 40):
        if wait:
            time.sleep(wait)
        r = s.post(url, json=body, headers={"User-Agent": UA, "Accept": "application/json"}, timeout=TIMEOUT)
        if r.status_code not in (429, 500, 502, 503, 504):
            break
    return r


def workday_name(slug: str, s: requests.Session) -> str | None:
    """Workday pages are a JS app, so ask the job API: a posting's hiringOrganization is the employer."""
    tenant, wd, site = slug.split("|")
    host = f"https://{tenant}.{wd}.myworkdayjobs.com"
    api = f"{host}/wday/cxs/{tenant}/{site}"
    r = post(s, f"{api}/jobs", {"appliedFacets": {}, "limit": 1, "offset": 0, "searchText": ""})
    if r.status_code == 200:
        posts = r.json().get("jobPostings") or []
        if posts and posts[0].get("externalPath"):
            d = get(s, f"{api}{posts[0]['externalPath']}")
            if d.status_code == 200:
                org = (d.json().get("hiringOrganization") or {}).get("name")
                name = clean(LEGAL_RX.sub("", drop_entity_number(org, slug) or ""))
                if name:
                    return name
    elif DEBUG:
        print("   workday", slug, r.status_code)
    return page_name(f"{host}/{site}", s)


def page_name(url: str, s: requests.Session) -> str | None:
    r = get(s, url)
    if r.status_code != 200:
        return None
    for rx in (APPDATA_RX, OG_RX, TITLE_RX):
        m = rx.search(r.text)
        if m and clean(m.group(1)):
            return clean(m.group(1))
    if DEBUG:
        print("   no name in page", url, r.text[:300].replace("\n", " "))
    return None


def lookup(row, s: requests.Session) -> tuple[int, str | None, str | None]:
    cid, kind, slug = row
    name = domain = None
    try:
        if kind == "greenhouse":
            r = get(s, f"https://boards-api.greenhouse.io/v1/boards/{slug}")
            if r.status_code == 200:
                name = clean(r.json().get("name"))
            elif DEBUG:
                print("   greenhouse", slug, r.status_code)
            r = get(s, f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs")
            if r.status_code == 200:
                for j in r.json().get("jobs", [])[:5]:
                    domain = own_domain(j.get("absolute_url"))
                    if domain:
                        break
        elif kind == "ashby":
            name = page_name(f"https://jobs.ashbyhq.com/{slug}", s)
        elif kind == "lever":
            name = page_name(f"https://jobs.lever.co/{slug}", s)
        elif kind == "workable":
            r = get(s, f"https://apply.workable.com/api/v1/widget/accounts/{slug}")
            if r.status_code == 200:
                name = clean(r.json().get("name"))
        elif kind == "smartrecruiters":
            r = get(s, f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=1")
            if r.status_code == 200:
                c = r.json().get("content") or []
                name = clean(((c[0].get("company") or {}).get("name")) if c else None)
        elif kind == "recruitee":
            r = get(s, f"https://{slug}.recruitee.com/api/offers/")
            if r.status_code == 200:
                offers = r.json().get("offers") or []
                name = clean(offers[0].get("company_name")) if offers else None
            name = name or page_name(f"https://{slug}.recruitee.com/", s)
        elif kind == "workday":
            name = workday_name(slug, s) or slug.split("|")[0].replace("-", " ").replace("_", " ").title()
    except (requests.RequestException, ValueError):
        pass
    return cid, name, domain


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int)
    ap.add_argument("--debug", action="store_true")
    ap.add_argument("--redo", help="re-name every active company of these ATS types, e.g. workday,recruitee")
    args = ap.parse_args()
    global DEBUG
    DEBUG = args.debug
    with psycopg.connect(db.dsn()) as conn:
        redo = [t for t in (args.redo or "").split(",") if t]
        rows = conn.execute("""select id, ats_type, ats_slug from companies
                               where active and (name = ats_slug or name is null or name like '%%|%%'
                                                 or lower(name) = any(%s) or ats_type = any(%s))
                               order by id""", (sorted(BAD_NAMES), redo)).fetchall()
        if args.limit:
            rows = rows[: args.limit]
        print(f"{len(rows)} companies still named by their slug")
        s = requests.Session()
        results = []
        named = 0
        with ThreadPoolExecutor(max_workers=6) as ex:
            # save as answers come in, so a timeout keeps the work done so far
            for i, (cid, name, domain) in enumerate(ex.map(lambda r: lookup(r, s), rows), 1):
                results.append((cid, name, domain))
                if name or domain:
                    conn.execute("""update companies set name = coalesce(%s, name),
                                                         domain = coalesce(domain, %s)
                                    where id = %s""", (name, domain, cid))
                    named += bool(name)
                if i % 100 == 0:
                    conn.commit()
                    print(f"  {i}/{len(rows)} looked up, {named} named", flush=True)
        conn.commit()
        print(f"named {named}/{len(rows)}; domains filled where found")
        by_kind: dict[str, list[int]] = {}
        for (cid, kind, slug), (_, name, _) in zip(rows, results):
            by_kind.setdefault(kind, [0, 0])
            by_kind[kind][0] += 1
            by_kind[kind][1] += bool(name)
        for kind, (n, ok) in sorted(by_kind.items()):
            print(f"  {kind}: named {ok}/{n}")
        for cid, name, _ in results[:15]:
            print("  ", cid, name)


if __name__ == "__main__":
    main()
