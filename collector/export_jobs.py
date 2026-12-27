"""Export the open, in-scope, US/remote-US jobs for the website, and optionally push them.

The site (aioperations.io) shows only the open rows of the dataset. This module is the hand-off:
  - data/export/open_jobs.json : full rows (for analysis and as an archive of what the site showed)
  - data/export/site_jobs.json : the compact feed the site reads (one object per job)
The compact feed is also written to the one-row table site_feed (sql/002_site_feed.sql), which the
site reads hourly with the publishable key. With --push, the feed is also POSTed to the site's
/wp-json/aio/v1/jobs endpoint (needs WP_SITE_URL, WP_USER, WP_APP_PASSWORD). Job tables are only read.

Usage: python -m collector.export_jobs [--push]
"""
from __future__ import annotations

import argparse
import json
import os
import re
from datetime import date, datetime, timezone
from decimal import Decimal

import psycopg
import requests
from psycopg.rows import dict_row

from . import counting, db, rules, scope
from .counting import display_name

# Both tracks (operations + engineering); the site separates them with the `tr` field.
QUERY = f"""
select j.id, j.company_id, c.name as company_name, c.ats_slug, c.ats_type, c.domain as company_domain,
       c.is_aggregator, j.employer_name, j.title_normalized, j.source_url, j.title,
       j.role_family, j.level, j.employment_type, j.remote, j.location_raw, j.city, j.state,
       j.pay_transparency_state, j.salary_min, j.salary_max, j.salary_currency, j.salary_period, j.salary_source,
       j.tools, j.description_raw, j.posted_at, j.first_seen, j.last_seen, j.confidence, j.scope_reason
from jobs j join companies c on c.id = j.company_id
where j.closed_at is null and {scope.DATASET_SQL}
order by j.first_seen desc, j.id desc
"""

# Whole-record numbers for the site's reference pages (open AND closed jobs, never deleted). Operations track.
RECORD = f"""
select count(*) filter (where {scope.OPERATIONS_SQL}) as in_scope_ever,
       count(*) filter (where {scope.OPERATIONS_SQL} and j.closed_at is not null) as closed_ever,
       count(*) filter (where {scope.ENGINEERING_SQL}) as engineering_ever,
       min(j.first_seen) filter (where {scope.OPERATIONS_SQL})::date as since,
       (select count(*) from collector_runs where finished_at is not null) as runs,
       (select max((started_at at time zone 'utc')::date) from collector_runs
         where finished_at is not null and companies_ok > 0) as collected_on
from jobs j
"""

# Full posting text goes to the site (Google's JobPosting rules want the complete description on the page).
MAX_DESC_CHARS = 40000

ROLE_HEAD = re.compile(r"(about the role|the role|role overview|what you['’]ll do|what you will do|responsibilities|"
                       r"the opportunity|your role|in this role|position summary|job summary|overview of the role)", re.I)


def _plain(v):
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    return v


def excerpt(text: str | None, limit: int = 330) -> str:
    """A short excerpt that starts at the role description when the posting has one."""
    t = re.sub(r"<[^>]+>", " ", text or "")
    t = re.sub(r"&nbsp;|&amp;", " ", t)
    t = re.sub(r"[ \t]+", " ", t)
    m = ROLE_HEAD.search(t)
    s = t[m.end():] if m and m.start() < len(t) * 0.7 else t
    s = s.lstrip(" :\n-—")
    out = ""
    for p in (p.strip() for p in s.split("\n")):
        if len(p) <= 40:
            continue
        if len(out) > 300:
            break
        out += (" " if out else "") + p
    if len(out) > limit:
        out = out[:limit].rsplit(" ", 1)[0] + "…"
    return out


def slugify(*parts: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", " ".join(p for p in parts if p).lower()).strip("-")
    return s[:80].rstrip("-")


def site_row(r: dict) -> dict:
    board = display_name(r["company_name"], r["ats_slug"])
    # VC / accelerator boards list portfolio companies' jobs: the employer comes from the posting.
    company = counting.employer(r)
    j = {
        "id": r["id"], "s": f"{slugify(r['title'], company)}-{r['id']}", "t": r["title"], "c": company,
        "rf": r["role_family"], "lv": r["level"], "et": r["employment_type"], "rm": r["remote"],
        "ml": r["location_raw"] if re.search(r"[;|]| or ", re.sub(r"\(.*?\)", "", r["location_raw"] or "")) else None,   # several places
        "loc": None if (r["city"] or r["state"]) else r["location_raw"], "city": r["city"], "st": r["state"],
        "smin": _plain(r["salary_min"]), "smax": _plain(r["salary_max"]), "sp": r["salary_period"],
        "cur": r["salary_currency"] if (r["salary_currency"] or "USD") != "USD" else None,   # left out of pay numbers
        "ss": r["salary_source"], "tools": rules.tool_names(r["tools"]), "url": r["source_url"],
        "posted": (_plain(r["posted_at"]) or "")[:10], "first": _plain(r["first_seen"])[:10],
        "pt": r["pay_transparency_state"], "ex": excerpt(r["description_raw"]),
        "tr": scope.track(r["role_family"]),                     # ops | eng
        "tn": r.get("title_normalized"),                         # for counting roles (company + normalized title)
        "rk": counting.role_key(r),
        "sb": board if company != board else None,               # source board when it is not the employer
        "ats": r.get("ats_type"),
        "d": (r["description_raw"] or "")[:MAX_DESC_CHARS],      # full posting text for the job page
    }
    return {k: v for k, v in j.items() if v not in (None, "", [])}


def push(feed: dict) -> None:
    site = os.environ["WP_SITE_URL"].rstrip("/")
    resp = requests.post(f"{site}/wp-json/aio/v1/jobs", json=feed, timeout=60,
                         auth=(os.environ["WP_USER"], os.environ["WP_APP_PASSWORD"]),
                         headers={"User-Agent": "aioperations-collector"})
    print(f"push -> {resp.status_code} {resp.text[:300]}")
    resp.raise_for_status()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--outdir", default="data/export")
    ap.add_argument("--push", action="store_true", help="POST the site feed to WordPress")
    args = ap.parse_args()
    with psycopg.connect(db.dsn(), row_factory=dict_row) as conn:
        rows = conn.execute(QUERY).fetchall()
        n_companies = conn.execute("select count(*) as n from companies where active").fetchone()["n"]
        record = conn.execute(RECORD).fetchone()
        boards_read = conn.execute("""select count(*) as n from companies where active and last_fetch_ok >=
                                      (select max(started_at) from collector_runs where finished_at is not null
                                       and companies_ok > 0) - interval '24 hours'""").fetchone()["n"]
    exported_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    os.makedirs(args.outdir, exist_ok=True)
    full = {"exported_at": exported_at, "companies_tracked": n_companies, "open_jobs": len(rows),
            "jobs": [{k: _plain(v) for k, v in r.items()} for r in rows]}
    with open(os.path.join(args.outdir, "open_jobs.json"), "w") as f:
        json.dump(full, f, ensure_ascii=False, indent=1)
    site_rows = [site_row(r) for r in rows]
    feed = {"exported_at": exported_at, "companies_tracked": n_companies, "record": {k: _plain(v) for k, v in record.items()},
            "tracks": {"ops": sum(1 for r in site_rows if r["tr"] == "ops"), "eng": sum(1 for r in site_rows if r["tr"] == "eng")},
            "min_confidence": scope.MIN_CONFIDENCE, "jobs": site_rows}
    ops_rows = [r for r in site_rows if r["tr"] == "ops"]
    # The day the employers' feeds were last read. An export without a new run must not look like fresh data.
    feed["collected_on"] = feed["record"].get("collected_on")
    feed["boards_read"] = boards_read       # read in the last day: the nightly time budget does not reach every board
    feed["counting_rules"] = counting.RULES_VERSION
    feed["headline"] = counting.headline([r for r in rows if scope.track(r["role_family"]) == "ops"])
    feed["roles"] = {"ops": len({r["rk"] for r in ops_rows}),
                     "eng": len({r["rk"] for r in site_rows if r["tr"] == "eng"})}
    feed["enterprise_ats_share"] = (round(100 * sum(1 for r in ops_rows if r.get("ats") in scope.ENTERPRISE_ATS)
                                          / len(ops_rows), 1) if ops_rows else None)
    with psycopg.connect(db.dsn()) as conn:
        # Idempotent site-facing SQL: the public feed table and the site's input functions.
        for name in ("002_site_feed.sql", "003_site_inputs.sql"):
            with open(os.path.join(os.path.dirname(__file__), "..", "sql", name)) as f:
                conn.execute(f.read())
        conn.execute("""insert into site_feed (id, exported_at, jobs_count, feed) values (1, %s, %s, %s)
                        on conflict (id) do update set exported_at = excluded.exported_at,
                        jobs_count = excluded.jobs_count, feed = excluded.feed""",
                     (exported_at, len(rows), json.dumps(feed, ensure_ascii=False)))
    with open(os.path.join(args.outdir, "site_jobs.json"), "w") as f:
        json.dump(feed, f, ensure_ascii=False, separators=(",", ":"))
    print(f"exported {len(rows)} open jobs ({feed['tracks']}), roles {feed['roles']}, "
          f"enterprise-ATS share of operations jobs {feed['enterprise_ats_share']}%, {n_companies} companies tracked")
    if args.push:
        push(feed)


if __name__ == "__main__":
    main()
