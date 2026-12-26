"""Nightly collector (Build Plan section 4).

1. For each active company: fetch its ATS feed.
2. Title pre-filter.
3. New jobs -> Claude classification -> jobs; every seen job -> job_snapshots; edits -> job_versions.
4. Jobs missing on 3 separate days with a successful fetch of their company -> closed_at.
5. Run counts -> collector_runs (health check), with per-host timing in notes.timing.

Speed (Dec 20 2026, target under 30 minutes): one thread pool per host group (POOLS), ETag /
If-None-Match on one-request feeds (304 = board unchanged), and quiet Workday boards read weekly.

Usage:  python -m collector.run [--limit-companies N] [--no-classify] [--all-boards] [--once-per-day]
Env:    DATABASE_URL (Supabase Postgres, session pooler URI), ANTHROPIC_API_KEY
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone

import psycopg
import requests
from psycopg.types.json import Jsonb

from . import ats, db, nearby, rules, spend
from .archive import Archive
from .classify import MODEL, MONTHLY_CAP_USD, VERSION, ClassifyError, classify, cost_usd
from .edits import is_edit, norm

CLOSE_AFTER_MISSES = 3
# Wider than our scope on purpose: a context series of how many job titles name AI at all.
AI_TITLE = re.compile(r"\b(ai|a\.i\.|genai|gen ai|llms?|agentic|ai agents?|machine learning|ml|artificial intelligence)\b", re.I)
TRACKED_FIELDS = ("title", "location_raw", "salary_min", "salary_max", "salary_period", "remote", "employment_type",
                  "description_hash")


def now() -> datetime:
    return datetime.now(timezone.utc)


def sha(s: str) -> str:
    return hashlib.sha256((s or "").encode()).hexdigest()[:16]


def posting_fields(p: ats.Posting) -> dict:
    loc = rules.parse_location(p.location_raw, p.country, p.region, p.workplace)
    elsewhere = rules.abroad(p.location_raw, p.description)
    if elsewhere:
        loc.update(us_eligible=False, country=elsewhere, state=None, pay_transparency_state=None)
    sal_source, sal = "none", {}
    if p.salary_min or p.salary_max:
        sal_source = "posted"
        sal = {"salary_min": p.salary_min, "salary_max": p.salary_max,
               "salary_currency": p.salary_currency or "USD", "salary_period": p.salary_period}
    else:
        parsed = rules.parse_salary(p.description, p.city or loc["city"], loc["state"])
        if parsed:
            sal_source, sal = "parsed", parsed
    return {
        "title": p.title, "source_url": p.source_url, "location_raw": p.location_raw,
        "city": rules.clean_city(p.city) or loc["city"], "state": loc["state"], "country": loc["country"],
        "remote": loc["remote"] or rules.work_arrangement(p.title, p.description), "us_eligible": loc["us_eligible"],
        "pay_transparency_state": loc["pay_transparency_state"],
        "employment_type": (p.employment_type or None),
        "salary_min": sal.get("salary_min"), "salary_max": sal.get("salary_max"),
        "salary_currency": sal.get("salary_currency"), "salary_period": sal.get("salary_period"),
        "salary_source": sal_source,
        "tools": rules.find_tools(p.title + "\n" + p.description),
        "description_raw": p.description, "description_hash": sha(p.description),
        "posted_at": p.posted_at,
    }


# Concurrency per host group (Dec 20 work order: nightly under 30 minutes). Each group has its own
# thread pool, so boards on a slow, rate-limited host (Workday, Workable) never hold up the others:
# the run takes as long as the slowest group, not the sum. 16 workers in all.
POOLS = {"greenhouse": 6, "workday": 3, "workable": 2, "other": 5}


def pool_of(ats_type: str) -> str:
    return ats_type if ats_type in POOLS else "other"


def fetch_all(companies):
    """Yields (company, postings, error, etag, not_modified) in completion order.
    companies: rows of (id, name, ats_type, slug, etag)."""
    import queue
    session = requests.Session()
    adapter = requests.adapters.HTTPAdapter(pool_connections=32, pool_maxsize=32)
    session.mount("https://", adapter)
    done: queue.Queue = queue.Queue(maxsize=64)   # bounded: fetchers wait if the database writer falls behind
    stop = threading.Event()

    def put(item):
        while not stop.is_set():
            try:
                done.put(item, timeout=1)
                return
            except queue.Full:
                continue

    def one(c):
        if stop.is_set():
            return
        cid, name, ats_type, slug, etag = c[:5]
        try:
            postings, new_etag = ats.fetch_conditional(ats_type, slug, session, etag)
            put((c, postings, None, new_etag, False))
        except ats.NotModified:
            put((c, None, None, etag, True))
        except ats.FeedError as e:
            put((c, None, str(e), None, False))
        except Exception as e:  # never let one board kill the run
            put((c, None, f"unexpected: {e!r}", None, False))

    pools = {g: ThreadPoolExecutor(max_workers=n, thread_name_prefix=g) for g, n in POOLS.items()}
    try:
        for c in companies:
            pools[pool_of(c[2])].submit(one, c)
        for _ in range(len(companies)):
            yield done.get()
    finally:
        stop.set()
        for p in pools.values():
            p.shutdown(wait=False, cancel_futures=True)


# Boards that cost a lot to read and have shown nothing for a week are re-read once a week instead of
# nightly, on a rotating weekday (company id mod 7), so each night reads about a seventh of them.
# Only Workday by default: a Workday board is 6+ searches and its whole-board total is unknown anyway,
# so nothing is lost. Other feeds are one request per board and their nightly whole-board totals are
# the denominator of "share of all openings" -- keep them daily (do not add them here without
# changing history.py to carry those totals forward).
WEEKLY_IF_QUIET = ("workday",)
QUIET_DAYS = 7          # last 7 daily reads found no title-family job, and nothing of ours is open there
DEAD_AFTER = 7          # boards that failed 7 nights in a row (removed, renamed) are also tried weekly
SELECT_COMPANIES = """
select c.id, c.name, c.ats_type, c.ats_slug,
       case when c.last_fetch_ok is not null and c.id %% 7 <> %(dow)s then c.feed_etag end as etag,
       c.last_fetch_ok,
       ( c.fetch_failures >= %(dead)s
         or ( c.ats_type = any(%(weekly)s)
              and not exists (select 1 from jobs j where j.company_id = c.id and j.closed_at is null)
              and (select count(*) filter (where s.family_jobs = 0) from
                     (select family_jobs from company_snapshots s where s.company_id = c.id
                      order by seen_at desc limit %(quiet)s) s) = %(quiet)s )
       ) as quiet
from companies c
where c.active and c.ats_type = any(%(types)s)
-- the nightly has a time budget: within each host group, boards with an open job of ours go first,
-- then the boards read longest ago, so a board cut off tonight is near the front tomorrow
order by exists (select 1 from jobs j where j.company_id = c.id and j.closed_at is null) desc,
         c.last_fetch_ok asc nulls first, c.id"""


def record_company_snapshot(cur, cid: int, ats_type: str, postings: list, day: date):
    """How many jobs the whole board had open today. Workday boards are searched for our titles,
    not listed in full, so their totals are unknown (null); SmartRecruiters reads stop at 2,000 postings."""
    complete = ats_type != "workday" and not (ats_type == "smartrecruiters" and len(postings) >= 2000)
    us_n = sum(1 for p in postings
               if rules.parse_location(p.location_raw, p.country, p.region, p.workplace)["us_eligible"])
    cur.execute("""insert into company_snapshots (company_id, seen_at, total_jobs, us_jobs, ai_title_jobs, family_jobs, complete)
                   values (%s, %s, %s, %s, %s, %s, %s)
                   on conflict (company_id, seen_at) do update set total_jobs = excluded.total_jobs,
                     us_jobs = excluded.us_jobs, ai_title_jobs = excluded.ai_title_jobs,
                     family_jobs = excluded.family_jobs, complete = excluded.complete""",
                (cid, day, len(postings) if complete else None, us_n if complete else None,
                 sum(1 for p in postings if AI_TITLE.search(p.title or "")),
                 sum(1 for p in postings if rules.prefilter(p.title)), complete))


def apply_classification(cur, job_id: int, out: dict, fields: dict):
    upd = {
        "in_scope": out["in_scope"], "scope_reason": out["scope_reason"], "confidence": out["confidence"],
        "title_normalized": out["title_normalized"], "role_family": out["role_family"], "level": out["level"],
        "classifier_model": MODEL, "classifier_version": VERSION, "classified_at": now(),
    }
    # Feed/rule values win where present; Claude fills gaps.
    if fields.get("us_eligible") is None:
        upd["us_eligible"] = out["us_eligible"]
    if not fields.get("remote") and out["remote"] in ("remote", "hybrid"):
        # an "onsite" that neither the feed nor the text rules found is a guess: stays "not stated"
        upd["remote"] = out["remote"]
    if not fields.get("state") and out["state"] and out["state"].upper() in rules.STATES:
        upd["state"] = out["state"].upper()
        upd["pay_transparency_state"] = upd["state"] in rules.PAY_TRANSPARENCY
    if not fields.get("employment_type") and out["employment_type"]:
        upd["employment_type"] = out["employment_type"]
    if fields.get("salary_source") == "none" and out["salary_min"]:
        upd.update(salary_min=out["salary_min"], salary_max=out["salary_max"] or out["salary_min"],
                   salary_period=out["salary_period"], salary_currency="USD", salary_source="parsed")
    if (out.get("employer") or "").strip():
        upd["employer_name"] = out["employer"].strip()[:200]
    tools = sorted(set(fields.get("tools") or []) | set(out["tools"] or []))
    upd["tools"] = tools
    sets = ", ".join(f"{k} = %({k})s" for k in upd)
    cur.execute(f"update jobs set {sets} where id = %(id)s", {**upd, "id": job_id})


def run(args) -> int:
    dsn = db.dsn()
    stats = dict(companies_ok=0, companies_failed=0, jobs_seen=0, jobs_new=0, jobs_closed=0, jobs_changed=0,
                 classified=0, classify_failed=0)
    notes = {"failures": [], "tokens": {"input": 0, "output": 0}}
    today = date.today()

    t0 = time.monotonic()

    with psycopg.connect(dsn, autocommit=False) as conn:
        cur = conn.cursor()
        if args.once_per_day:
            # the scheduled run can start hours late; if the watchdog (or a hand run) already
            # collected today, don't spend another run's minutes doing it again
            cur.execute("""select id from collector_runs where finished_at is not null and companies_ok > 0
                           and started_at >= date_trunc('day', now() at time zone 'utc') at time zone 'utc'""")
            if cur.fetchone():
                print("a finished run already exists for today (UTC); nothing to do")
                return 0
        cur.execute("insert into collector_runs (started_at) values (now()) returning id")
        run_id = cur.fetchone()[0]
        conn.commit()

        cur.execute("select to_regclass('public.company_snapshots') is not null")
        has_company_snapshots = cur.fetchone()[0]   # sql/004_history.sql applied
        cur.execute("""select exists (select 1 from information_schema.columns
                       where table_name = 'companies' and column_name = 'feed_etag')""")
        has_etag = cur.fetchone()[0]                # sql/012_nightly_speed.sql applied
        if has_etag and has_company_snapshots:
            cur.execute(SELECT_COMPANIES, {"types": sorted(ats.FETCHERS), "weekly": list(WEEKLY_IF_QUIET),
                                           "quiet": QUIET_DAYS, "dead": DEAD_AFTER, "dow": today.toordinal() % 7})
            rows = cur.fetchall()
        else:
            cur.execute("""select id, name, ats_type, ats_slug, null, last_fetch_ok, false from companies
                           where active and ats_type = any(%(types)s) order by id""", {"types": sorted(ats.FETCHERS)})
            rows = cur.fetchall()
        # quiet boards: read only on their weekday (id mod 7), or every night with --all-boards
        companies = [r for r in rows if args.all_boards or not r[6] or r[0] % 7 == today.toordinal() % 7]
        if args.limit_companies:
            companies = companies[:int(args.limit_companies)]
        notes["boards"] = {"active": len(rows), "read": len(companies), "quiet_skipped": len(rows) - len(companies)}
        print(f"boards: {len(rows)} active, {len(companies)} to read tonight "
              f"({len(rows) - len(companies)} quiet boards wait for their weekday)", flush=True)
        prev_ok = {r[0]: r[5] for r in companies}
        near = nearby.Tracker(conn, posting_fields)   # nearby titles, own tables (sql/015); never touches jobs
        companies = [r if near.keeps_etag(r[0]) else (*r[:4], None, *r[5:]) for r in companies]
        archive = Archive(today, run_id)   # raw payloads of every board (C8), when ARCHIVE=github
        if not args.limit_companies:
            due = {r[0] for r in companies}
            for r in rows:
                if r[0] not in due:
                    archive.skipped(r[0], r[2], r[3])
        to_classify: list[tuple[int, str, ats.Posting, dict]] = []
        group_secs: dict[str, float] = {}
        unchanged = 0
        deadline = t0 + args.max_minutes * 60 if args.max_minutes else None
        handled = 0
        done_ids: set[int] = set()

        for (cid, cname, ats_type, slug, *_), postings, err, etag, not_modified in fetch_all(companies):
            if deadline and time.monotonic() > deadline:
                # out of time: boards not read tonight are left as they are (no miss, no failure counted;
                # misses count only days with a successful read) and go first tomorrow
                break
            group_secs[pool_of(ats_type)] = time.monotonic() - t0   # when each host group finished
            handled += 1
            done_ids.add(cid)
            if handled % 500 == 0:
                print(f"  {handled}/{len(companies)} boards, {round((time.monotonic() - t0) / 60)} min, "
                      f"ok {stats['companies_ok']}, failed {stats['companies_failed']}, "
                      f"429s {sum(k for _, k in ats.STATS.values())}", flush=True)
            archive.board(cid, ats_type, slug, postings, not_modified=not_modified, etag=etag, error=err)
            if err:
                stats["companies_failed"] += 1
                notes["failures"].append({"company": cname, "ats": ats_type, "slug": slug, "error": err[:200]})
                cur.execute("update companies set fetch_failures = fetch_failures + 1 where id = %s", (cid,))
                conn.commit()
                continue
            stats["companies_ok"] += 1
            cur.execute("update companies set last_fetch_ok = now(), fetch_failures = 0, last_seen = now() where id = %s", (cid,))
            on_board = postings                            # everything read, for the nearby titles below
            # Jobs of ours on this board, whatever their title says today: an employer that renames a job has not closed it.
            cur.execute("select ats_job_id from jobs where company_id = %s and closed_at is null", (cid,))
            ours = {r[0] for r in cur.fetchall()}
            postings = [p for p in postings or [] if not p.nearby_only or p.ats_job_id in ours]
            if has_etag:
                cur.execute("update companies set feed_etag = %s where id = %s", (etag, cid))

            if not_modified:
                # 304: the board is byte-for-byte what we read last time. It is still a successful read
                # for today: carry the board totals forward, and mark seen every job that was on it then.
                unchanged += 1
                if has_company_snapshots:
                    cur.execute("""insert into company_snapshots (company_id, seen_at, total_jobs, us_jobs, ai_title_jobs,
                                     family_jobs, complete)
                                   select company_id, %s, total_jobs, us_jobs, ai_title_jobs, family_jobs, complete
                                   from company_snapshots where company_id = %s and seen_at < %s
                                   order by seen_at desc limit 1
                                   on conflict (company_id, seen_at) do nothing""", (today, cid, today))
                cur.execute("""update jobs set last_seen = now(), missed_runs = 0
                               where company_id = %s and closed_at is null and last_seen >= %s returning id""",
                            (cid, prev_ok[cid]))
                seen_ids = [r[0] for r in cur.fetchall()]
                stats["jobs_seen"] += len(seen_ids)
                for job_id in seen_ids:
                    cur.execute("insert into job_snapshots (job_id, seen_at, status) values (%s, %s, 'open') "
                                "on conflict do nothing", (job_id, today))
                postings = []
            elif has_company_snapshots:   # whole-board counts, every day: the denominator for "share of all openings"
                record_company_snapshot(cur, cid, ats_type, postings, today)
                seen_ids = []
            else:
                seen_ids = []

            done_jobs: set[str] = set()
            for p in postings:
                hit = rules.prefilter(p.title) or ("renamed" if p.ats_job_id in ours else None)
                if not hit or p.ats_job_id in done_jobs:   # Workable lists a job once per city: the first one counts
                    continue
                done_jobs.add(p.ats_job_id)
                f = posting_fields(p)
                stats["jobs_seen"] += 1
                cur.execute("select id, title, location_raw, salary_min, salary_max, salary_period, remote, "
                            "employment_type, description_hash, closed_at from jobs where company_id=%s and ats_job_id=%s",
                            (cid, p.ats_job_id))
                row = cur.fetchone()
                if row is None:
                    cur.execute(
                        """insert into jobs (company_id, ats_job_id, source_url, title, location_raw, city, state, country,
                             remote, us_eligible, pay_transparency_state, employment_type, salary_min, salary_max,
                             salary_currency, salary_period, salary_source, tools, description_raw, description_hash,
                             posted_at, prefilter_hit)
                           values (%(cid)s, %(aid)s, %(source_url)s, %(title)s, %(location_raw)s, %(city)s, %(state)s,
                             %(country)s, %(remote)s, %(us_eligible)s, %(pay_transparency_state)s, %(employment_type)s,
                             %(salary_min)s, %(salary_max)s, %(salary_currency)s, %(salary_period)s, %(salary_source)s,
                             %(tools)s, %(description_raw)s, %(description_hash)s, %(posted_at)s, %(hit)s)
                           returning id""",
                        {**f, "cid": cid, "aid": p.ats_job_id, "hit": hit})
                    job_id = cur.fetchone()[0]
                    cur.execute("insert into job_raw (job_id, payload) values (%s, %s)", (job_id, Jsonb(p.raw)))
                    stats["jobs_new"] += 1
                    to_classify.append((job_id, cname, p, f))
                else:
                    job_id = row[0]
                    old = dict(zip(TRACKED_FIELDS, row[1:9]))
                    if not p.description:              # the posting page did not load: keep the text we have
                        f["description_raw"] = f["description_hash"] = None
                    same_text = f["description_hash"] in (None, old["description_hash"])
                    changed = False
                    for k in TRACKED_FIELDS:
                        if is_edit(k, old[k], f.get(k), same_text, f["salary_source"]):
                            cur.execute("insert into job_versions (job_id, field, old_value, new_value) values (%s,%s,%s,%s)",
                                        (job_id, k, norm(old[k]), norm(f.get(k))))
                            changed = True
                    if is_edit("title", old["title"], p.title, False, None):
                        # a new title can move a job in or out of scope: read it again, unless a review decided it
                        cur.execute("select 1 from scope_reviews where job_id = %s", (job_id,))
                        if not cur.fetchone():
                            to_classify.append((job_id, cname, p, f))
                    if f.get("us_eligible") is False:
                        # location rule says non-US (e.g. after the Dec 20 country fix): correct older rows
                        cur.execute("""update jobs set us_eligible = false, state = null, country = %s
                                       where id = %s and us_eligible is distinct from false returning id""",
                                    (f.get("country"), job_id))
                        if cur.fetchone():
                            cur.execute("insert into job_versions (job_id, field, old_value, new_value) "
                                        "values (%s,'us_eligible','true','false')", (job_id,))
                            changed = True
                    if row[9] is not None:  # reappeared after we closed it
                        cur.execute("insert into job_versions (job_id, field, old_value, new_value) values (%s,'closed_at',%s,null)",
                                    (job_id, str(row[9])))
                        cur.execute("update jobs set closed_at = null, reopened_count = reopened_count + 1 where id = %s", (job_id,))
                        changed = True
                    if changed:
                        stats["jobs_changed"] += 1
                        cur.execute("insert into job_raw (job_id, payload) values (%s, %s)", (job_id, Jsonb(p.raw)))
                        cur.execute(
                            """update jobs set title=%(title)s, source_url=%(source_url)s, location_raw=%(location_raw)s,
                                 salary_min=coalesce(%(salary_min)s, salary_min), salary_max=coalesce(%(salary_max)s, salary_max),
                                 salary_period=coalesce(%(salary_period)s, salary_period),
                                 salary_currency=coalesce(%(salary_currency)s, salary_currency),
                                 salary_source=case when %(salary_min)s::numeric is null then salary_source else %(salary_source)s end,
                                 remote=coalesce(%(remote)s, remote), employment_type=coalesce(%(employment_type)s, employment_type),
                                 description_raw=coalesce(%(description_raw)s, description_raw),
                                 description_hash=coalesce(%(description_hash)s, description_hash),
                                 tools=(select array(select distinct unnest(tools || %(tools)s::text[]))) where id=%(id)s""",
                            {**f, "id": job_id})
                    cur.execute("update jobs set last_seen = now(), missed_runs = 0 where id = %s", (job_id,))
                seen_ids.append(job_id)
                cur.execute("insert into job_snapshots (job_id, seen_at, status) values (%s, %s, 'open') "
                            "on conflict do nothing", (job_id, today))

            # misses only count when the company's feed was fetched successfully, and at most once per
            # UTC day: several runs in one day (re-runs, a cancelled run) must not close a job early.
            # company_snapshots has one row per company per day with a successful read (today's is written above).
            if has_company_snapshots:
                cur.execute("""update jobs j set missed_runs = (
                                   select count(distinct s.seen_at) from company_snapshots s
                                   where s.company_id = j.company_id and s.seen_at > j.last_seen::date)
                               where j.company_id = %s and j.closed_at is null and j.last_seen::date < %s
                                 and not (j.id = any(%s))""", (cid, today, seen_ids))
            else:
                cur.execute("""update jobs set missed_runs = missed_runs + 1
                               where company_id = %s and closed_at is null and last_seen::date < %s
                                 and not (id = any(%s))""", (cid, today, seen_ids))
            cur.execute("""update jobs set closed_at = now() where company_id = %s and closed_at is null
                             and missed_runs >= %s returning id""", (cid, CLOSE_AFTER_MISSES))
            stats["jobs_closed"] += len(cur.fetchall())
            conn.commit()
            near.board(cid, on_board, today, not_modified=not_modified, prev_ok=prev_ok[cid])

        # also classify anything left unclassified by an earlier failed run
        cur.execute("""select j.id, c.name, j.title, j.location_raw, j.description_raw, j.salary_min, j.salary_max,
                              j.us_eligible, j.remote, j.state, j.employment_type, j.salary_source, j.tools
                       from jobs j join companies c on c.id=j.company_id
                       where j.classified_at is null and not (j.id = any(%s)) limit 200""",
                    ([t[0] for t in to_classify],))
        backlog = cur.fetchall()

        if not args.no_classify:
            items = [(jid, cn, p.title, p.location_raw, p.description,
                      f"{f['salary_min']}-{f['salary_max']} {f['salary_period']}" if f["salary_min"] else None, f)
                     for jid, cn, p, f in to_classify]
            for r in backlog:
                f = dict(us_eligible=r[7], remote=r[8], state=r[9], employment_type=r[10], salary_source=r[11], tools=r[12])
                items.append((r[0], r[1], r[2], r[3], r[4], f"{r[5]}-{r[6]}" if r[5] else None, f))
            month_spend = spend.month_spend(conn)   # shared monthly cap (classification, profiles, requirements)
            notes["tokens"]["cost_usd"] = 0.0
            for jid, cn, title, loc, desc, sal, f in items:
                if month_spend + notes["tokens"]["cost_usd"] >= MONTHLY_CAP_USD:
                    notes["cap_reached"] = True
                    break
                try:
                    out = classify(cn, title, loc, desc, sal)
                except ClassifyError as e:
                    stats["classify_failed"] += 1
                    notes["failures"].append({"job_id": jid, "classify_error": str(e)[:200]})
                    continue
                notes["tokens"]["input"] += out["_usage"]["input"]
                notes["tokens"]["output"] += out["_usage"]["output"]
                notes["tokens"]["cost_usd"] += cost_usd(MODEL, out["_usage"]["input"], out["_usage"]["output"])
                apply_classification(cur, jid, out, f)
                conn.commit()
                stats["classified"] += 1

        if handled < len(companies):
            for r in companies:
                if r[0] not in done_ids:
                    archive.skipped(r[0], r[2], r[3])
            notes["boards"]["unread_time_budget"] = len(companies) - handled
            print(f"time budget of {args.max_minutes} min reached: {len(companies) - handled} boards left for tomorrow",
                  flush=True)
        notes["nearby"] = near.finish(today)
        notes["archive"] = archive.close()
        notes["timing"] = {"fetch_groups_done_sec": {g: round(v) for g, v in group_secs.items()},
                           "total_sec": round(time.monotonic() - t0), "not_modified_boards": unchanged,
                           "requests": {h: {"n": n, "http_429": k} for h, (n, k) in sorted(ats.STATS.items())}}
        cur.execute(f"""update collector_runs set finished_at = now(), {", ".join(f"{k} = %({k})s" for k in stats)},
                        notes = %(notes)s where id = %(run_id)s""", {**stats, "notes": Jsonb(notes), "run_id": run_id})
        conn.commit()

    print(json.dumps({**stats, "tokens": notes["tokens"], "failures": len(notes["failures"]),
                      "boards": notes["boards"], "nearby": notes["nearby"], "timing": notes["timing"], "archive": notes["archive"]}, indent=2))
    from collections import Counter
    kinds = Counter(f"{f.get('ats')}: {f['error'][:40]}" for f in notes["failures"] if "error" in f)
    for k, n in kinds.most_common(10):
        print(f"  fetch failures {n:5d}  {k}")
    # fail the Action only if most boards failed (feed outage or bad credentials), not for a few dead boards
    return 1 if stats["companies_ok"] == 0 and companies else 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit-companies", type=int)
    ap.add_argument("--no-classify", action="store_true")
    ap.add_argument("--all-boards", action="store_true", help="also read quiet boards that are not due tonight")
    ap.add_argument("--once-per-day", action="store_true", help="exit if a run already finished today (UTC)")
    ap.add_argument("--max-minutes", type=float, default=float(os.environ.get("NIGHTLY_MAX_MINUTES") or 30),
                    help="stop reading boards after this many minutes (0 = no limit); the rest go first next night")
    args = ap.parse_args()
    sys.exit(run(args))


if __name__ == "__main__":
    main()
