"""Resolve candidate companies to a public ATS board and add them to `companies`.

Input CSV columns: name, domain, slugs (optional, ';'-separated guesses), source
For each candidate we try slug guesses on Greenhouse, Lever and Ashby and keep the first
board that answers. With --csv-out and no DATABASE_URL it only writes the resolved list.

Usage: python -m collector.seed data/company_candidates.csv [--csv-out data/companies_resolved.csv]
"""
from __future__ import annotations

import argparse
import csv
import os
import re
from concurrent.futures import ThreadPoolExecutor

import requests

from . import ats, db, rules


def guesses(name: str, domain: str, extra: str) -> list[str]:
    out = [s.strip() for s in (extra or "").split(";") if s.strip()]
    base = re.sub(r"[^a-z0-9]+", "", name.lower())
    dashed = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    dom = (domain or "").lower().split(".")[0] if domain else ""
    for s in (base, dashed, dom, base + "ai", base + "hq", base + "inc"):
        if s and s not in out:
            out.append(s)
    return out


def resolve(row: dict, session: requests.Session):
    for slug in guesses(row["name"], row.get("domain", ""), row.get("slugs", "")):
        for kind in ("greenhouse", "ashby", "lever"):
            try:
                jobs = ats.fetch(kind, slug, session)
            except ats.FeedError:
                continue
            if kind == "lever" and not jobs:
                continue          # Lever returns [] for unknown slugs; only trust boards with postings
            hits = sum(1 for p in jobs if rules.prefilter(p.title))
            return {**row, "ats_type": kind, "ats_slug": slug, "open_jobs": len(jobs), "prefilter_hits": hits}
    return {**row, "ats_type": None, "ats_slug": None, "open_jobs": 0, "prefilter_hits": 0}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("csv_in")
    ap.add_argument("--csv-out")
    args = ap.parse_args()
    rows = list(csv.DictReader(open(args.csv_in, newline="", encoding="utf-8")))
    session = requests.Session()
    with ThreadPoolExecutor(max_workers=10) as ex:
        results = list(ex.map(lambda r: resolve(r, session), rows))
    found = [r for r in results if r["ats_type"]]
    print(f"{len(found)}/{len(rows)} candidates resolved to a public board; "
          f"{sum(r['prefilter_hits'] for r in found)} title pre-filter hits today")
    for r in results:
        if not r["ats_type"]:
            print("  not found:", r["name"])

    if args.csv_out:
        with open(args.csv_out, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=["name", "domain", "ats_type", "ats_slug", "open_jobs", "prefilter_hits", "source"])
            w.writeheader()
            for r in found:
                w.writerow({k: r.get(k) for k in w.fieldnames})

    if os.environ.get("DATABASE_URL") or os.environ.get("SUPABASE_DB_PASSWORD"):
        dsn = db.dsn()
        import psycopg
        with psycopg.connect(dsn) as conn:
            for r in found:
                # the same board under other letter case is already tracked: use the spelling we have
                have = conn.execute("""select ats_slug from companies where ats_type = %s and lower(ats_slug) = lower(%s)
                                       order by active desc, id limit 1""", (r["ats_type"], r["ats_slug"])).fetchone()
                r["ats_slug"] = have[0] if have else r["ats_slug"]
                conn.execute("""insert into companies (name, domain, ats_type, ats_slug, source)
                                values (%s, %s, %s, %s, %s)
                                on conflict (ats_type, ats_slug) do update set active = true""",
                             (r["name"], r.get("domain") or None, r["ats_type"], r["ats_slug"], r.get("source") or "seed_list"))
            n = conn.execute("select count(*) from companies where active").fetchone()[0]
        print(f"companies table now has {n} active companies")


if __name__ == "__main__":
    main()
