"""Print the dataset numbers used in the weekly Northstar report.

Usage: python -m collector.report
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import psycopg

from . import db, scope

_ENT = ", ".join(f"'{a}'" for a in scope.ENTERPRISE_ATS)

QUERIES = [
    ("companies tracked (active)", "select count(*) from companies where active"),
    ("jobs ever recorded (title matches)", "select count(*) from jobs"),
    ("jobs in scope, ever", "select count(*) from jobs where in_scope"),
    ("open, in scope, US or remote-US", "select count(*) from open_jobs"),
    ("open engineering track (agent builders), US", "select count(*) from open_jobs_engineering"),
    ("companies with an open in-scope US job", "select count(distinct company_id) from open_jobs"),
    ("open in-scope US jobs with posted salary", "select count(*) from open_jobs where salary_min is not null"),
    ("avg posted salary range (annual)",
     "select round(avg(salary_min)) || ' - ' || round(avg(salary_max)) from open_jobs "
     "where salary_min is not null and coalesce(salary_period,'year') = 'year'"),
    ("remote", "select count(*) from open_jobs where remote = 'remote'"),
    ("open engineering-track jobs (own tab, not in the numbers above)", "select count(*) from open_jobs_engineering"),
    ("open operations roles (company + normalized title; multi-location copies counted once)",
     "select count(distinct (company_id, lower(coalesce(title_normalized, title)))) from open_jobs"),
    ("share of open operations jobs from enterprise ATS (Workday, SmartRecruiters, Workable, Recruitee)",
     "select round(100.0 * count(*) filter (where c.ats_type in (" + _ENT + ")) / nullif(count(*), 0), 1) || '%' "
     "from open_jobs o join companies c on c.id = o.company_id"),
]


# ops / eng columns come from the same views as the headline numbers (so reviewed keeps count),
# low confidence = in scope, US, but in neither view.
BREAKDOWN = """select c.ats_type,
       count(*) filter (where j.in_scope) as in_scope_open,
       count(*) filter (where j.in_scope and j.us_eligible is false) as non_us,
       count(*) filter (where j.in_scope and j.us_eligible is not false
                        and j.id not in (select id from open_jobs) and j.id not in (select id from open_jobs_engineering)) as low_conf,
       count(*) filter (where j.id in (select id from open_jobs_engineering)) as eng,
       count(*) filter (where j.id in (select id from open_jobs)) as ops_us
from jobs j join companies c on c.id = j.company_id
where j.closed_at is null group by 1 order by 1"""


def main():
    with psycopg.connect(db.dsn()) as conn:
        for label, sql in QUERIES:
            try:
                v = conn.execute(sql).fetchone()[0]
            except Exception as e:  # keep printing the rest
                conn.rollback()
                v = f"error: {e.__class__.__name__}"
            print(f"{label}: {v}")
        print("active companies by ATS:", dict(conn.execute(
            "select ats_type, count(*) from companies where active group by 1 order by 1").fetchall()))
        print("open jobs by ATS: ats | in scope | non-US | low confidence | engineering | ops US")
        for row in conn.execute(BREAKDOWN):
            print("  " + " | ".join(str(x) for x in row))
        pipeline_health(conn)


def pipeline_health(conn):
    """Last 7 days of nightly runs and watchdog events: a missed day must show up in the weekly report."""
    print("nightly runs, last 7 days (UTC): day | runs | finished | boards read | failed | minutes")
    for row in conn.execute("""select (started_at at time zone 'utc')::date, count(*), count(finished_at),
                                      max(companies_ok), max(companies_failed),
                                      round(max(extract(epoch from finished_at - started_at)) / 60)
                               from collector_runs where started_at > now() - interval '7 days'
                               group by 1 order by 1"""):
        print("  " + " | ".join(str(x) for x in row))
    try:
        rows = conn.execute("""select day, kind, at from pipeline_events where at > now() - interval '7 days'
                               and kind <> 'db_backup' order by at""").fetchall()
        backup = conn.execute("select max(at) from pipeline_events where kind = 'db_backup'").fetchone()[0]
    except Exception:   # sql/012 not applied yet
        conn.rollback()
        return
    late = backup is None or datetime.now(timezone.utc) - backup > timedelta(days=2)
    print("last tested database copy stored:", f"{backup:%Y-%m-%d %H:%M} UTC" if backup else "none",
          "<-- OVERDUE, check the database-backup workflow" if late else "")
    print("watchdog events, last 7 days:", "none" if not rows else "")
    for day, kind, at in rows:
        print(f"  {day} {kind} (at {at:%Y-%m-%d %H:%M} UTC)")


if __name__ == "__main__":
    main()
