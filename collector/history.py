"""Nightly history: freeze the day's numbers and build the public trends feed.

Runs after the collector (last step of the nightly workflow). Two steps:
1. daily_stats: the day's numbers (open, new and closed jobs, pay, roles, levels, tools, the whole-market
   denominator from company_snapshots) stored as they were that day, so later re-classification never
   rewrites history. Only the given day is (re)computed.
2. site_stats: one JSON document for aioperations.io/trends/ (series from daily_stats + whole-record
   numbers: days open, pay changes, reposts, repeat hirers, share of each company's openings).

Usage:  python -m collector.history [--date YYYY-MM-DD] [--no-site] [--print]
Env:    DATABASE_URL or SUPABASE_DB_PASSWORD
"""
from __future__ import annotations

import argparse
import json
import statistics
from collections import defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from . import db, scope, vocabulary
from .export_jobs import display_name

# On the board on day %(d)s: seen that night (job_snapshots), or, when its company's feed could not be read
# that night (rate limit, outage), still open and seen in the 7 days before. Without the second part a
# feed failure would look like jobs vanishing. company_snapshots exist from Dec 20 2026 on.
ON_BOARD = """(
  exists (select 1 from job_snapshots s where s.job_id = j.id and s.seen_at = %(d)s)
  or ((j.closed_at is null or j.closed_at::date > %(d)s)
      and exists (select 1 from company_snapshots x where x.seen_at = %(d)s)
      and not exists (select 1 from company_snapshots x where x.company_id = j.company_id and x.seen_at = %(d)s)
      and exists (select 1 from job_snapshots s where s.job_id = j.id
                    and s.seen_at between %(d)s::date - 7 and %(d)s::date - 1)))"""
# Operations track only (the headline numbers).
OPEN_ON_DAY = f"select j.* from jobs j where {scope.OPERATIONS_SQL} and {ON_BOARD}"
SCOPE = scope.OPERATIONS_SQL
ENGINEERING_ON_DAY = f"select count(*) as n from jobs j where {scope.ENGINEERING_SQL} and {ON_BOARD}"
FIRST_DAY = "2026-12-19"   # first nightly collection of the full board list
PAY_FIELDS = ("salary_min", "salary_max", "salary_period")
DAY_BUCKETS = ((0, 7, "0–7 days"), (8, 30, "8–30 days"), (31, 60, "31–60 days"), (61, 90, "61–90 days"),
               (91, 10 ** 6, "Over 90 days"))


def _plain(v):
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    return v


def annual_mid(j: dict) -> float | None:
    """Midpoint of a posted annual range in USD, or None. Same rule as the site's salary pages."""
    lo, hi = j.get("salary_min"), j.get("salary_max")
    if lo is None and hi is None:
        return None
    if (j.get("salary_period") or "year") != "year" or (j.get("salary_currency") or "USD") != "USD":
        return None
    lo, hi = float(lo if lo is not None else hi), float(hi if hi is not None else lo)
    mid = (lo + hi) / 2
    return mid if 20000 <= mid <= 1_000_000 else None


# ---------------------------------------------------------------- step 1: one day's numbers
def day_rows(cur, d: date) -> list[tuple[str, str, float | None, int | None]]:
    cur.execute(OPEN_ON_DAY, {"d": d})
    jobs = cur.fetchall()
    rows: list[tuple[str, str, float | None, int | None]] = []
    n = len(jobs)
    rows.append(("open_jobs", "", n, n))
    rows.append(("companies_hiring", "", len({j["company_id"] for j in jobs}), n))
    # Open roles: multi-location copies of one requisition counted once (company + normalized title).
    rows.append(("open_roles", "", len({scope.role_key(str(j["company_id"]), j["title_normalized"], j["title"])
                                        for j in jobs}), n))
    remote = sum(1 for j in jobs if j["remote"] == "remote")
    rows.append(("remote_share", "", round(100 * remote / n, 1) if n else None, n))
    mids = [m for m in (annual_mid(j) for j in jobs) if m]
    rows.append(("median_pay", "", round(statistics.median(mids)) if mids else None, len(mids)))
    rows.append(("pay_posted_share", "", round(100 * len(mids) / n, 1) if n else None, n))
    for key, metric in (("role_family", "role"), ("level", "level"), ("remote", "arrangement")):
        c: dict[str, int] = defaultdict(int)
        for j in jobs:
            c[j[key] or "unknown"] += 1
        rows += [(metric, k, v, n) for k, v in c.items()]
    tools: dict[str, int] = defaultdict(int)
    for j in jobs:
        for t in j["tools"] or []:
            tools[t] += 1
    rows += [("tool", k, v, n) for k, v in tools.items()]
    rows += vocabulary.day_rows(jobs)   # vocabulary index + agent platforms (work order Dec 20, C11/C12)

    cur.execute(ENGINEERING_ON_DAY, {"d": d})
    rows.append(("open_jobs_engineering", "", cur.fetchone()["n"], None))
    cur.execute(f"select count(*) as n from jobs j where {SCOPE} and j.first_seen::date = %(d)s", {"d": d})
    rows.append(("new_jobs", "", cur.fetchone()["n"], None))
    cur.execute(f"select count(*) as n from jobs j where {SCOPE} and j.closed_at::date = %(d)s", {"d": d})
    rows.append(("closed_jobs", "", cur.fetchone()["n"], None))
    cur.execute(f"""select count(distinct v.job_id) as n from job_versions v join jobs j on j.id = v.job_id
                    where {SCOPE} and v.changed_at::date = %(d)s and v.field = any(%(f)s)""", {"d": d, "f": list(PAY_FIELDS)})
    rows.append(("pay_changed_jobs", "", cur.fetchone()["n"], None))

    cur.execute("""select count(*) as boards, sum(total_jobs) filter (where complete) as total,
                          sum(us_jobs) filter (where complete) as us, sum(ai_title_jobs) filter (where complete) as ai,
                          sum(family_jobs) as family, count(*) filter (where complete) as complete_boards
                   from company_snapshots where seen_at = %(d)s""", {"d": d})
    m = cur.fetchone()
    if m["boards"]:
        rows += [("market_boards_read", "", m["boards"], None), ("market_total_jobs", "", m["total"], m["complete_boards"]),
                 ("market_us_jobs", "", m["us"], m["complete_boards"]), ("market_ai_title_jobs", "", m["ai"], m["complete_boards"]),
                 ("market_family_title_jobs", "", m["family"], m["boards"])]
    return rows


def freeze_day(conn, d: date) -> int:
    cur = conn.cursor(row_factory=dict_row)
    rows = day_rows(cur, d)
    # rows are never deleted: a re-run of the same day zeroes that day's old values, then overwrites
    cur.execute("update daily_stats set value = null, n = null, computed_at = now() where date = %s", (d,))
    for metric, dim, value, n in rows:
        cur.execute("""insert into daily_stats (date, metric, dim, value, n) values (%s, %s, %s, %s, %s)
                       on conflict (date, metric, dim) do update set value = excluded.value, n = excluded.n,
                         computed_at = now()""", (d, metric, dim, value, n))
    conn.commit()
    return len(rows)


# ---------------------------------------------------------------- step 2: the site's trends feed
def series(cur) -> dict:
    cur.execute("select date, metric, dim, value from daily_stats where value is not null order by date")
    by: dict[tuple[str, str], dict[str, float]] = defaultdict(dict)
    dates: set[str] = set()
    for r in cur.fetchall():
        ds = r["date"].isoformat()
        by[(r["metric"], r["dim"])][ds] = float(r["value"])
        if r["metric"] == "open_jobs":
            dates.add(ds)
    days = sorted(dates)

    def s(metric, dim=""):
        vals = by.get((metric, dim), {})
        return [vals.get(d) for d in days]

    out = {"dates": days}
    for k in ("open_jobs", "new_jobs", "closed_jobs", "companies_hiring", "median_pay", "remote_share",
              "pay_posted_share", "pay_changed_jobs", "market_boards_read", "market_total_jobs", "market_us_jobs",
              "market_ai_title_jobs", "market_family_title_jobs"):
        out[k] = s(k)
    # The first collection day (Dec 19 2026) recorded every job already open as "new": not a day's flow.
    if days and days[0] == FIRST_DAY:
        out["new_jobs"][0] = None
    # AI operations jobs per 10,000 US openings at the companies we read (complete boards only)
    out["per_10k_us_openings"] = [round(10000 * o / u, 2) if o is not None and u else None
                                  for o, u in zip(out["open_jobs"], out["market_us_jobs"])]
    out["ai_title_share"] = [round(100 * a / t, 2) if a is not None and t else None
                             for a, t in zip(out["market_ai_title_jobs"], out["market_total_jobs"])]
    latest = days[-1] if days else None
    for metric in ("tool", "role", "level"):
        dims = sorted({dm for (mt, dm) in by if mt == metric},
                      key=lambda dm: -(by[(metric, dm)].get(latest) or 0))
        out[metric] = {dm: s(metric, dm) for dm in dims}
    return out


def durations(cur) -> dict:
    cur.execute(f"""select d.days_open, d.is_closed, d.start_unknown, d.role_family
                    from job_durations d join jobs j on j.id = d.id where {SCOPE}""")
    rows = cur.fetchall()

    def summary(vals):
        vals = [v for v in vals if v is not None and v >= 0]
        buckets = [{"label": lab, "n": sum(1 for v in vals if lo <= v <= hi)} for lo, hi, lab in DAY_BUCKETS]
        return {"n": len(vals), "median": statistics.median(vals) if vals else None, "buckets": buckets}

    closed = [r for r in rows if r["is_closed"] and not r["start_unknown"]]
    opened = [r for r in rows if not r["is_closed"] and not r["start_unknown"]]
    by_role = {}
    for rf in sorted({r["role_family"] for r in closed if r["role_family"]}):
        v = [r["days_open"] for r in closed if r["role_family"] == rf]
        if len(v) >= 3:
            by_role[rf] = {"n": len(v), "median": statistics.median(v)}
    return {"closed": summary([r["days_open"] for r in closed]), "open_age": summary([r["days_open"] for r in opened]),
            "closed_by_role": by_role, "start_unknown": sum(1 for r in rows if r["start_unknown"])}


def pay_changes(cur, limit=30) -> dict:
    cur.execute(f"""select v.job_id, v.changed_at, v.field, v.old_value, v.new_value, j.title, c.name, c.ats_slug
                    from job_versions v join jobs j on j.id = v.job_id join companies c on c.id = j.company_id
                    where {SCOPE} and v.field = any(%(f)s) order by v.changed_at desc""", {"f": list(PAY_FIELDS)})
    rows = cur.fetchall()
    events: dict[tuple[int, str], dict] = {}
    for r in rows:   # one line per job per day: min and max edits together
        k = (r["job_id"], r["changed_at"].date().isoformat())
        e = events.setdefault(k, {"date": k[1], "title": r["title"], "company": display_name(r["name"], r["ats_slug"]),
                                  "changes": {}})
        e["changes"][r["field"]] = [r["old_value"], r["new_value"]]
    ev = list(events.values())
    up = down = 0
    for e in ev:
        c = e["changes"].get("salary_max") or e["changes"].get("salary_min")
        try:
            if c and c[0] is not None and float(c[1]) > float(c[0]):
                up += 1
            elif c and c[0] is not None and float(c[1]) < float(c[0]):
                down += 1
        except (TypeError, ValueError):
            pass
    return {"events": len(ev), "jobs": len({k[0] for k in events}), "raised": up, "cut": down, "recent": ev[:limit]}


def reposts(cur) -> dict:
    cur.execute(f"select count(*) as n from jobs j where {SCOPE} and reopened_count > 0")
    reopened = cur.fetchone()["n"]
    cur.execute(f"""select count(*) as n from jobs j where {SCOPE} and exists (
                      select 1 from jobs o where o.company_id = j.company_id and o.id <> j.id
                        and lower(o.title) = lower(j.title) and o.closed_at is not null and o.closed_at < j.first_seen)""")
    return {"reopened": reopened, "reposted_same_title": cur.fetchone()["n"]}


def repeat_hirers(cur, limit=20) -> list[dict]:
    cur.execute(f"""select c.name, c.ats_slug, count(*) as ever, count(*) filter (where j.closed_at is null) as open_now,
                           min(coalesce(least(j.posted_at, j.first_seen), j.first_seen))::date as first_job,
                           max(j.first_seen)::date as latest_new
                    from jobs j join companies c on c.id = j.company_id where {SCOPE}
                    group by c.id having count(*) >= 2 order by count(*) desc, max(j.first_seen) desc limit %s""", (limit,))
    return [{"company": display_name(r["name"], r["ats_slug"]), "ever": r["ever"], "open_now": r["open_now"],
             "first_job": _plain(r["first_job"]), "latest_new": _plain(r["latest_new"])} for r in cur.fetchall()]


def company_share(cur, limit=20) -> dict:
    cur.execute("select max(seen_at) as d from company_snapshots")
    d = cur.fetchone()["d"]
    if not d:
        return {"date": None, "rows": []}
    cur.execute(f"""select c.name, c.ats_slug, s.total_jobs, s.us_jobs, s.ai_title_jobs,
                           (select count(*) from jobs j join job_snapshots js on js.job_id = j.id and js.seen_at = s.seen_at
                             where j.company_id = c.id and {SCOPE}) as aiops
                    from company_snapshots s join companies c on c.id = s.company_id
                    where s.seen_at = %s and s.complete and s.total_jobs > 0""", (d,))
    rows = [r for r in cur.fetchall() if r["aiops"]]
    tot = sum(r["total_jobs"] for r in rows)
    out = [{"company": display_name(r["name"], r["ats_slug"]), "aiops": r["aiops"], "total": r["total_jobs"],
            "ai_titles": r["ai_title_jobs"], "share": round(100 * r["aiops"] / r["total_jobs"], 1)} for r in rows]
    out.sort(key=lambda r: (-r["aiops"], -r["share"]))
    return {"date": d.isoformat(), "companies": len(out), "aiops": sum(r["aiops"] for r in out), "total": tot,
            "rows": out[:limit]}


def offers(cur) -> dict:
    cur.execute("select count(*) as n, percentile_cont(0.5) within group (order by base) as median from offer_reports "
                "where base between 20000 and 1000000")
    r = cur.fetchone()
    return {"n": r["n"], "median_base": _plain(r["median"]) if r["n"] >= 5 else None}


def build_site_stats(conn) -> dict:
    cur = conn.cursor(row_factory=dict_row)
    s = series(cur)
    return {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "first_day": s["dates"][0] if s["dates"] else None,
        "days_of_data": len(s["dates"]),
        "series": s,
        "durations": durations(cur),
        "pay_changes": pay_changes(cur),
        "reposts": reposts(cur),
        "repeat_hirers": repeat_hirers(cur),
        "company_share": company_share(cur),
        "offers": offers(cur),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", type=date.fromisoformat, default=datetime.now(timezone.utc).date())
    ap.add_argument("--no-site", action="store_true", help="only freeze the day, do not update site_stats")
    ap.add_argument("--print", action="store_true", help="print the site JSON")
    args = ap.parse_args()
    with psycopg.connect(db.dsn()) as conn:
        n = freeze_day(conn, args.date)
        print(f"daily_stats {args.date}: {n} rows")
        if args.no_site:
            return
        st = build_site_stats(conn)
        conn.execute("""insert into site_stats (id, generated_at, stats) values (1, now(), %s)
                        on conflict (id) do update set generated_at = now(), stats = excluded.stats""",
                     (Jsonb(json.loads(json.dumps(st, default=_plain))),))
        conn.commit()
        txt = json.dumps(st, default=_plain, indent=1)
        print(f"site_stats: {len(txt):,} bytes, {st['days_of_data']} day(s) of data since {st['first_day']}")
        if args.print:
            print(txt)


if __name__ == "__main__":
    main()
