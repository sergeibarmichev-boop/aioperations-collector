"""Read the stored postings again with today's rules and correct our own mistakes.

The nightly run reads a posting once, with the rules of that day. When a rule turns out to be wrong (Dec 22, 2026: a
posting that said nothing about the arrangement was recorded as on-site), the stored jobs keep the mistake. This applies
the current rules to the text and feed fields we already hold. It asks no employer site and costs nothing.

- Arrangement: the employer's own field, then the location line, then the posting text. "onsite" that none of them says
  becomes empty (not stated). A remote or hybrid that Claude read in the text is kept.
- Pay read from the text: the range for the job's own place. Never replaced by nothing.
- Pay in another currency: the US range, when the employer gives one.
- A job labelled US by the feed that is in another country leaves the US lists (rules.abroad). The row stays.
- City spelling, and which states require pay in the posting.
Corrections of ours are not employer edits, so they are not written to job_versions; every change is printed instead.

Usage: python -m collector.recheck [--apply] [--job ID]      (without --apply it only prints)
"""
from __future__ import annotations

import argparse
from collections import Counter

import psycopg
from psycopg.rows import dict_row

from . import ats, db, rules

QUERY = """
select j.id, c.name, c.ats_type, j.title, j.location_raw, j.city, j.state, j.remote, j.pay_transparency_state, j.us_eligible, j.country,
       j.salary_min, j.salary_max, j.salary_currency, j.salary_period, j.salary_source, j.description_raw,
       (select r.payload from job_raw r where r.job_id = j.id order by r.id desc limit 1) as raw
from jobs j join companies c on c.id = j.company_id order by j.id"""


def workplace(kind: str, raw: dict) -> str | None:
    """The employer's own arrangement field, from the stored feed record (same fields as collector/ats.py)."""
    loc = raw.get("location") if isinstance(raw.get("location"), dict) else {}
    if kind == "lever":
        return raw.get("workplaceType")
    if kind == "ashby":
        return raw.get("workplaceType") or ("remote" if raw.get("isRemote") else None)
    if kind == "smartrecruiters":
        return "remote" if loc.get("remote") else "hybrid" if loc.get("hybrid") else None
    if kind == "workable":
        return "remote" if raw.get("telecommuting") else None
    if kind == "recruitee":
        return "remote" if raw.get("remote") else "hybrid" if raw.get("hybrid") else None
    if kind == "workday":
        return (raw.get("info") or {}).get("remoteType")
    return None


def corrections(j: dict) -> dict:
    """The fields of one stored job that today's rules read differently."""
    elsewhere = rules.abroad(j["location_raw"], j["description_raw"]) if j["us_eligible"] is not False else None
    if elsewhere:
        out = {"us_eligible": False, "country": elsewhere, "state": None, "pay_transparency_state": None}
        return {k: v for k, v in out.items() if j[k] != v}
    raw = j["raw"] or {}
    loc = rules.parse_location(j["location_raw"], None, None, workplace(j["ats_type"], raw))
    out: dict = {}

    arrangement = loc["remote"] or rules.work_arrangement(j["title"], j["description_raw"])
    if arrangement is None and j["remote"] in ("remote", "hybrid"):
        arrangement = j["remote"]
    out["remote"] = arrangement

    many = loc["remote"] == "remote" and not loc["state"] and (j["location_raw"] or "").lower().count("remote") > 1
    out["city"] = None if many else rules.clean_city(j["city"])
    out["state"] = None if many else j["state"]
    out["pay_transparency_state"] = (out["state"] in rules.PAY_TRANSPARENCY) if out["state"] else None

    pay = None
    if j["salary_source"] == "posted":
        if j["ats_type"] == "ashby" and (j["salary_currency"] or "USD") != "USD":
            pay = ats.ashby_pay(raw.get("compensation"))
            pay = pay if pay and pay["salary_currency"] == "USD" else None
    else:
        pay = rules.parse_salary(j["description_raw"], out["city"], out["state"])
        if pay:
            pay["salary_source"] = "parsed"
    out.update(pay or {})
    return {k: v for k, v in out.items() if (float(j[k]) if k in ("salary_min", "salary_max") and j[k] is not None else j[k]) != v}


NEARBY = """
select n.id, n.company_id, n.title, n.location_raw, n.city, n.state, n.remote, n.us_eligible, n.country, n.salary_min, n.salary_max, n.salary_currency,
       n.salary_period, n.salary_source, n.pay_transparency_state, n.description_raw, c.name, 'nearby' as ats_type, c.ats_type as board, null as raw
from (select *, null::boolean as pay_transparency_state from nearby_jobs) n join companies c on c.id = n.company_id"""


FEED_SAYS_ARRANGEMENT = ("ashby", "lever", "workday")


def nearby(conn, apply: bool) -> None:
    """Same corrections for the nearby titles. Their feed record is not kept, so where the feed has its own arrangement
    field the stored value stays: it was read from that field and cannot be checked here."""
    fixed = 0
    for j in conn.execute(NEARBY).fetchall():
        fix = corrections(j)
        fix.pop("pay_transparency_state", None)
        if j["board"] in FEED_SAYS_ARRANGEMENT:
            fix.pop("remote", None)
        if not fix:
            continue
        fixed += 1
        if "us_eligible" in fix:
            print(f"nearby {j['id']} {j['name']} | {j['title'][:60]} | {j['location_raw']} | outside the US: {fix['country']}")
        else:
            print(f"nearby {j['id']} {j['name']} | {j['title'][:60]} | " + ", ".join(f"{k}: {j[k]} -> {v}" for k, v in fix.items()))
        if apply:
            sets = ", ".join(f"{k} = %({k})s" for k in fix)
            conn.execute(f"update nearby_jobs set {sets} where id = %(id)s", {**fix, "id": j["id"]})
    print(f"nearby titles: {'corrected' if apply else 'would correct'} {fixed} jobs")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="write the corrections (default: print them)")
    ap.add_argument("--job", type=int, help="only this job id (the nearby titles are left alone)")
    args = ap.parse_args()
    with psycopg.connect(db.dsn(), row_factory=dict_row) as conn:
        fields: Counter = Counter()
        jobs = 0
        for j in conn.execute(QUERY).fetchall():
            if args.job and j["id"] != args.job:
                continue
            fix = corrections(j)
            if not fix:
                continue
            jobs += 1
            fields.update(fix.keys())
            print(f"{j['id']} {j['name']} | {j['title'][:60]} | " +
                  "; ".join(f"{k}: {j[k]} -> {v}" for k, v in fix.items()))
            if args.apply:
                sets = ", ".join(f"{k} = %({k})s" for k in fix)
                conn.execute(f"update jobs set {sets} where id = %(id)s", {**fix, "id": j["id"]})
        if not args.job and conn.execute("select to_regclass('public.nearby_jobs') as t").fetchone()["t"]:
            nearby(conn, args.apply)
        conn.commit()
    print(f"{'corrected' if args.apply else 'would correct'} {jobs} jobs: {dict(fields)}")


if __name__ == "__main__":
    main()
