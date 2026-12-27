"""Nearby job titles, tracked apart from the AI operations dataset (approved Dec 22, 2026).

Five groups next to the profession: forward deployed engineer, AI implementation, AI enablement, AI automation,
applied AI. They live in their own tables (sql/017_nearby_jobs.sql). Nothing here writes to jobs, job_snapshots,
company_snapshots or daily_stats, so the AI operations count, Index, salaries and trends cannot move.
A posting can be in both places (an "AI Automation Specialist" is an AI operations job and an AI automation
job); the `open_jobs_outside_core` number counts only those the main dataset does not already have.

Title rules only, no Claude calls, so this adds nothing to the monthly classifier budget. MLOps, AIOps, generic
ML engineering and research are out.

A group changes only by editing GROUPS / ADJACENT / NEVER *and* RULES_VERSION together. The next run then
ignores each board's saved ETag once, so unchanged boards are re-read with the new rules.

  python -m collector.nearby scan --out DIR                read Greenhouse/Ashby/Lever boards, no database needed
  python -m collector.nearby import DIR/nearby-DATE.ndjson.gz   load such a file as that day's record (the nightly
                                                           run does this by itself for new files in data/nearby/)
  python -m collector.nearby freeze [--date YYYY-MM-DD]    (re)compute one day's numbers
"""
from __future__ import annotations

import argparse
import csv
import glob
import gzip
import json
import os
import re
import statistics
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone

from . import rules, scope
from .edits import is_edit, norm

RULES_VERSION = "n1-2026-12-22"

_AI = r"(?:ai|a\.i\.|gen\s?ai|generative ai|agentic(?: ai)?|llms?|artificial intelligence)"
_GAP = r"[\s&/,+\-–—:()|]+(?:and\s+)?"          # what may stand between two words of a title
# First match wins, so each posting is in exactly one group.
GROUPS = [
    ("forward_deployed", r"\bforward[\s\-]+deploy(?:ed|ment)\b|\bfds?es?\b"),
    ("ai_implementation", rf"\b{_AI}{_GAP}(?:\w+{_GAP})?(?:implementation|deployment)s?\b|"
                          rf"\b(?:implementation|deployment)(?:\s+\w+)?{_GAP}{_AI}\b|\bdeployment strategist\b"),
    ("ai_enablement", rf"\b{_AI}{_GAP}(?:\w+{_GAP}){{0,2}}(?:enablement|adoption|transformation)\b|"
                      rf"\b(?:enablement|adoption|transformation){_GAP}(?:\w+{_GAP})?{_AI}\b"),
    ("ai_automation", rf"\b(?:{_AI}|intelligent){_GAP}(?:\w+{_GAP})?automations?\b|\bautomations?{_GAP}{_AI}\b"),
    ("applied_ai", r"\bapplied\s+(?:gen(?:erative)?\s*)?ai\b"),
]
GROUP_KEYS = tuple(k for k, _ in GROUPS)
_GROUPS = [(k, re.compile(p, re.I)) for k, p in GROUPS]

# Out of the project's scope altogether: not recorded. A forward deployed ML engineer is still a forward deployed
# engineer, so this list does not apply to that group.
NEVER = re.compile(r"\b(ml\s?ops|aiops|machine learning|ml engineer|research(?:er)?|scientist|data cent(?:er|re)|datacenter|"
                   r"infrastructure deployment|infra deployment|compute deployment)\b", re.I)
# Names the group but is another job. Recorded with fit = 'adjacent' and left out of the counts.
ADJACENT = re.compile(
    r"\b(recruiter|recruiting (?:manager|lead|partner|coordinator|specialist|intern)|talent (?:acquisition|partner)|sourcer|"
    r"product (?:manager|management|marketing|owner|lead|designer)|account (?:executive|manager)|"
    r"sales (?:enablement|development)|partner manager|counsel|designer|strategy (?:&|and) operations)\b", re.I)
# "Automation" also means machines and software testing.
ADJACENT_AUTOMATION = re.compile(
    r"\b(robotics?|satellites?|hvac|controls engineer|security|test automation|automation (?:&|and) test(?:ing)?|qa|"
    r"quality assurance)\b", re.I)

TRACKED = ("title", "location_raw", "salary_min", "salary_max", "salary_period", "remote", "employment_type",
           "description_hash")
COLUMNS = ("title", "source_url", "location_raw", "city", "state", "country", "remote", "us_eligible", "employment_type",
           "salary_min", "salary_max", "salary_currency", "salary_period", "salary_source", "tools", "description_raw",
           "description_hash", "posted_at")
# Days read without the database. The files hold full postings: keep them out of a public repository.
PENDING_DIR = os.environ.get("NEARBY_PENDING_DIR") or os.path.join(os.path.dirname(__file__), "..", "data", "nearby")
CLOSE_AFTER_MISSES = 3          # same rule as the main dataset


def match(title: str | None) -> tuple[str, str] | None:
    """(group, 'role' | 'adjacent') for a title, or None."""
    if not title:
        return None
    for key, rx in _GROUPS:
        if rx.search(title):
            if key != "forward_deployed" and NEVER.search(title):
                return None
            other = ADJACENT.search(title) or (key == "ai_automation" and ADJACENT_AUTOMATION.search(title))
            return key, "adjacent" if other else "role"
    return None


# ---------------------------------------------------------------- nightly hook (called by run.py)
class Tracker:
    """Everything run.py needs. A failure here is noted and never stops or alters the main collection."""

    def __init__(self, conn, posting_fields):
        self.conn, self.fields = conn, posting_fields
        cur = conn.cursor()
        cur.execute("select to_regclass('public.nearby_daily') is not null")
        self.enabled = cur.fetchone()[0]             # sql/017 applied
        self.stats = {"enabled": self.enabled, "rules": RULES_VERSION, "seen": 0, "new": 0, "changed": 0,
                      "closed": 0, "errors": 0}
        if not self.enabled:
            return
        self._import_pending(cur)
        cur.execute("select company_id from nearby_boards where rules_version = %s", (RULES_VERSION,))
        self.current = {r[0] for r in cur.fetchall()}
        cur.execute("select distinct company_id from nearby_jobs where closed_at is null")
        self.with_open = {r[0] for r in cur.fetchall()}
        conn.commit()

    def _import_pending(self, cur):
        """Load scan files saved while the nightly run was down, once each, oldest first."""
        try:
            cur.execute("select source from nearby_imports")
            done = {r[0] for r in cur.fetchall()}
            for path in sorted(glob.glob(os.path.join(PENDING_DIR, "nearby-*.ndjson.gz"))):
                if os.path.basename(path) not in done:
                    self.stats.setdefault("imported", []).append(import_file(self.conn, path, self.fields))
        except Exception as e:
            self.conn.rollback()
            self.stats["errors"] += 1
            self.stats["import_error"] = f"{e.__class__.__name__}: {str(e)[:200]}"

    def keeps_etag(self, company_id: int) -> bool:
        """False when the board has not been read with today's rules: its ETag must not be sent."""
        return not self.enabled or company_id in self.current

    def board(self, cid: int, postings, today: date, *, not_modified: bool, prev_ok):
        """Call after the main dataset's commit for this board (successful reads only)."""
        if not self.enabled:
            return
        try:
            self._board(self.conn.cursor(), cid, postings or [], today, not_modified, prev_ok)
            self.conn.commit()
        except Exception as e:
            self.conn.rollback()
            self.stats["errors"] += 1
            self.stats.setdefault("first_error", f"company {cid}: {e.__class__.__name__}: {str(e)[:200]}")

    def _board(self, cur, cid, postings, today, not_modified, prev_ok):
        hits = [(p, m) for p in postings if (m := match(p.title))]
        if cid not in self.current:
            cur.execute("""insert into nearby_boards (company_id, rules_version) values (%s, %s)
                           on conflict (company_id) do update set rules_version = excluded.rules_version, read_at = now()""",
                        (cid, RULES_VERSION))
        if not_modified:
            if cid in self.with_open:                # unchanged board: every job on it at the last read is still there
                cur.execute("""with seen as (update nearby_jobs set last_seen = now(), missed_runs = 0
                                             where company_id = %s and closed_at is null and last_seen >= %s returning id)
                               insert into nearby_snapshots (job_id, seen_at) select id, %s from seen
                               on conflict do nothing""", (cid, prev_ok, today))
                self.stats["seen"] += cur.rowcount
        elif hits or cid in self.with_open:
            for k, v in upsert(cur, cid, hits, self.fields, datetime.now(timezone.utc), today).items():
                self.stats[k] += v
        if cid in self.with_open:                    # misses: distinct days this board was read without the job
            cur.execute("""update nearby_jobs j set missed_runs = (
                               select count(distinct s.seen_at) from company_snapshots s
                               where s.company_id = j.company_id and s.seen_at > j.last_seen::date)
                           where j.company_id = %s and j.closed_at is null and j.last_seen::date < %s""", (cid, today))
            cur.execute("""update nearby_jobs set closed_at = now()
                           where company_id = %s and closed_at is null and missed_runs >= %s""", (cid, CLOSE_AFTER_MISSES))
            self.stats["closed"] += cur.rowcount
        self.current.add(cid)

    def finish(self, today: date) -> dict:
        if self.enabled:
            try:
                self.stats["daily_rows"] = freeze_day(self.conn, today)
            except Exception as e:
                self.conn.rollback()
                self.stats["freeze_error"] = f"{e.__class__.__name__}: {str(e)[:200]}"
        return self.stats


def upsert(cur, cid: int, hits, fields, at: datetime, day: date) -> dict:
    """Record one board's matching postings as seen at `at` (a past time when loading a file)."""
    out = {"seen": 0, "new": 0, "changed": 0}
    if not hits:
        return out
    cur.execute(f"select ats_job_id, id, closed_at, last_seen, group_key, fit, rules_version, {', '.join(TRACKED)} "
                "from nearby_jobs where company_id = %s and ats_job_id = any(%s)", (cid, [p.ats_job_id for p, _ in hits]))
    known = {r[0]: r[1:] for r in cur.fetchall()}
    done = set()
    for p, (group, fit) in hits:
        if p.ats_job_id in done:                     # a feed can list one posting twice
            continue
        done.add(p.ats_job_id)
        f = {k: v for k, v in fields(p).items() if k in COLUMNS}
        row = known.get(p.ats_job_id)
        if row is None:
            cur.execute(f"""insert into nearby_jobs (company_id, ats_job_id, group_key, fit, rules_version, first_seen, last_seen,
                              {', '.join(COLUMNS)})
                            values (%(cid)s, %(aid)s, %(group)s, %(fit)s, %(ver)s, %(at)s, %(at)s,
                              {', '.join(f'%({c})s' for c in COLUMNS)}) returning id""",
                        {**f, "cid": cid, "aid": p.ats_job_id, "group": group, "fit": fit, "ver": RULES_VERSION, "at": at})
            job_id = cur.fetchone()[0]
            out["new"] += 1
        else:
            job_id, closed_at, last_seen, old_group, old_fit, old_ver, *old = row
            if at >= last_seen:                      # a file older than what we already know only adds its day
                if not p.description:                # the posting text did not load: keep what we have
                    f["description_raw"] = f["description_hash"] = None
                was = dict(zip(TRACKED, old))
                same_text = f["description_hash"] in (None, was["description_hash"])
                moved = [(k, norm(o), norm(f.get(k))) for k, o in was.items() if norm(f.get(k)) not in (None, norm(o))]
                edits = [(k, o, n) for k, o, n in moved if is_edit(k, o, n, same_text, f["salary_source"])]
                if (old_group, old_fit) != (group, fit):
                    edits.append(("group", f"{old_group}/{old_fit}", f"{group}/{fit}"))
                if closed_at is not None:
                    edits.append(("closed_at", str(closed_at), None))
                for k, o, n in edits:
                    cur.execute("insert into nearby_versions (job_id, changed_at, field, old_value, new_value) "
                                "values (%s, %s, %s, %s, %s)", (job_id, at, k, o, n))
                out["changed"] += bool(edits)
                if edits or moved:                   # "moved" alone: the same posting, read better by newer rules
                    sets = ", ".join(f"{c} = coalesce(%({c})s, {c})" for c in COLUMNS)
                    cur.execute(f"update nearby_jobs set {sets} where id = %(id)s", {**f, "id": job_id})
                cur.execute("""update nearby_jobs set last_seen = %s, missed_runs = 0, group_key = %s, fit = %s, rules_version = %s,
                                 reopened_count = reopened_count + (closed_at is not null)::int, closed_at = null
                               where id = %s""", (at, group, fit, RULES_VERSION, job_id))
            else:
                cur.execute("update nearby_jobs set first_seen = least(first_seen, %s) where id = %s", (at, job_id))
        cur.execute("insert into nearby_snapshots (job_id, seen_at) values (%s, %s) on conflict do nothing", (job_id, day))
        out["seen"] += 1
    return out


# ---------------------------------------------------------------- frozen daily numbers
# On the board that day: seen, or its board could not be read that day and it was seen in the 7 days before.
ON_BOARD = """(exists (select 1 from nearby_snapshots s where s.job_id = j.id and s.seen_at = %(d)s)
  or ((j.closed_at is null or j.closed_at::date > %(d)s)
      and not exists (select 1 from company_snapshots x where x.company_id = j.company_id and x.seen_at = %(d)s)
      and exists (select 1 from nearby_snapshots s where s.job_id = j.id
                  and s.seen_at between %(d)s::date - 7 and %(d)s::date - 1)))"""
# A job found the first time its board is read was not posted that day: it is not a new job.
KNOWN_BOARD = """(exists (select 1 from nearby_boards b where b.company_id = j.company_id and b.first_read < %(d)s)
  or exists (select 1 from nearby_snapshots s join nearby_jobs o on o.id = s.job_id
             where o.company_id = j.company_id and s.seen_at < %(d)s))"""
IN_CORE = f"""exists (select 1 from jobs c where c.company_id = n.company_id and c.ats_job_id = n.ats_job_id
                      and {scope.DATASET_SQL.replace('j.', 'c.')})"""


def _annual_mid(j: dict) -> float | None:
    from .counting import annual_mid                  # one salary rule for the whole project
    return annual_mid(j)


def employer(j: dict) -> str:
    """Company name. A company's second board made for LinkedIn ("SingleStore-LinkedIn") is the same company."""
    from .counting import display_name
    name = re.sub(r"[\s\-]+linkedin$", "", display_name(j.get("company_name"), j.get("ats_slug")), flags=re.I)
    if "|" in (j.get("ats_slug") or ""):         # Workday names can carry a payroll code: "100 Salesforce"
        name = re.sub(r"^\d+\s+", "", name)
    return name


def one_per_posting(jobs: list[dict]) -> list[dict]:
    """A board tracked twice ("Acme" and "acme" are one Ashby board) gives each posting once, from the older entry."""
    out: dict[tuple, dict] = {}
    for j in sorted(jobs, key=lambda j: j["company_id"]):
        out.setdefault((j["ats_type"], j["ats_slug"].lower(), j["ats_job_id"]), j)
    return list(out.values())


def day_jobs(cur, d: date) -> list[dict]:
    """The postings that count on day d, all groups. The daily numbers and the site feed both start here."""
    cur.execute(f"""select n.*, {IN_CORE} as in_core, c.ats_type, c.ats_slug, c.name as company_name
                    from nearby_jobs n join companies c on c.id = n.company_id
                    where n.id in (select j.id from nearby_jobs j where j.fit = 'role' and {ON_BOARD})""", {"d": d})
    return one_per_posting(cur.fetchall())


def freeze_day(conn, d: date) -> int:
    from psycopg.rows import dict_row
    cur = conn.cursor(row_factory=dict_row)
    jobs = day_jobs(cur, d)
    rows = []
    for g in GROUP_KEYS:
        mine = [j for j in jobs if j["group_key"] == g]
        us = [j for j in mine if j["us_eligible"]]
        n = len(us)
        mids = [m for m in map(_annual_mid, us) if m]
        rows += [(g, "open_jobs", "", n, n),
                 (g, "open_jobs_outside_core", "", sum(1 for j in us if not j["in_core"]), n),
                 (g, "open_roles", "", len({scope.role_key(employer(j), None, j["title"]) for j in us}), n),
                 (g, "companies_hiring", "", len({employer(j) for j in us}), n),
                 (g, "location_unknown", "", sum(1 for j in mine if j["us_eligible"] is None), len(mine)),
                 (g, "remote_jobs", "", sum(1 for j in us if j["remote"] == "remote"), n),
                 (g, "median_pay", "", round(statistics.median(mids)) if mids else None, len(mids))]
        for metric, vals in (("ats", [j["ats_type"] for j in us]), ("tool", [t for j in us for t in rules.tool_names(j["tools"])])):
            rows += [(g, metric, v, vals.count(v), n) for v in sorted(set(vals))]
        for metric, cond in (("new_jobs", f"first_seen::date = %(d)s and {KNOWN_BOARD}"), ("closed_jobs", "closed_at::date = %(d)s")):
            cur.execute(f"select count(*) as n from nearby_jobs j where group_key = %(g)s and fit = 'role' and us_eligible "
                        f"and {cond}", {"g": g, "d": d})
            rows.append((g, metric, "", cur.fetchone()["n"], None))
    # A day before the nightly run tracked these titles exists only as a file, however many boards the main run read.
    cur.execute("""select (select count(*) from company_snapshots where seen_at = %(d)s
                             and %(d)s >= (select min(first_read) from nearby_boards)) as nightly,
                          (select max(boards_ok) from nearby_imports where seen_at = %(d)s) as file""", {"d": d})
    b = cur.fetchone()
    rows.append(("all", "boards_read", "", max(b["nightly"], b["file"] or 0), None))   # coverage: read before comparing days
    # rows are never deleted: a re-run blanks the day, then writes it again
    cur.execute("update nearby_daily set value = null, n = null, computed_at = now() where date = %s", (d,))
    cur.executemany("""insert into nearby_daily (date, group_key, metric, dim, value, n, rules_version)
                       values (%s, %s, %s, %s, %s, %s, %s)
                       on conflict (date, group_key, metric, dim) do update set value = excluded.value, n = excluded.n,
                         rules_version = excluded.rules_version, computed_at = now()""",
                    [(d, *r, RULES_VERSION) for r in rows])
    conn.commit()
    return len(rows)


# ---------------------------------------------------------------- reading boards without the database
SCAN_POOLS = {"greenhouse": 6, "ashby": 3, "lever": 2}
_FILE_FIELDS = ("ats_job_id", "title", "source_url", "location_raw", "description", "posted_at", "employment_type",
                "workplace", "country", "region", "city", "salary_min", "salary_max", "salary_currency", "salary_period")


def board_list(paths) -> list[tuple[str, str]]:
    """Distinct (ats_type, slug) of the scannable systems. Rows marked live = False are boards that never answered."""
    out: dict[tuple[str, str], None] = {}
    for path in paths:
        with open(path, newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                if r["ats_type"] in SCAN_POOLS and r.get("live", "True") != "False":
                    out.setdefault((r["ats_type"], r["ats_slug"]))
    return list(out)


def scan(paths, outdir: str) -> dict:
    """Two files: nearby-DATE (full postings that match a nearby group or the main title filter) and
    listing-DATE (id, title, location, date of every posting on every board read)."""
    import requests

    from . import ats
    day = datetime.now(timezone.utc).date()
    os.makedirs(outdir, exist_ok=True)
    session = requests.Session()
    session.mount("https://", requests.adapters.HTTPAdapter(pool_maxsize=16))
    lock = threading.Lock()
    st = {"date": day.isoformat(), "rules": RULES_VERSION, "boards_ok": 0, "boards_failed": 0, "postings": 0, "matches": 0}
    names = {k: os.path.join(outdir, f"{k}-{day}.ndjson.gz") for k in ("nearby", "listing")}
    # written under a temporary name: an interrupted scan never looks like a complete day
    files = {k: gzip.open(p + ".part", "wt", encoding="utf-8") for k, p in names.items()}

    def one(kind, slug):
        try:
            postings, err = ats.fetch(kind, slug, session), None
        except Exception as e:
            postings, err = [], str(e)[:200]
        at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        head = {"a": kind, "s": slug, "at": at}
        keep = [p for p in postings if match(p.title) or rules.prefilter(p.title)]
        with lock:
            st["boards_failed" if err else "boards_ok"] += 1
            st["postings"] += len(postings)
            st["matches"] += len(keep)
            files["listing"].write(json.dumps({**head, "err": err, "j": [
                [p.ats_job_id, p.title, p.location_raw, p.posted_at and p.posted_at.date().isoformat()] for p in postings]}) + "\n")
            for p in keep:
                files["nearby"].write(json.dumps({**head, "p": {k: getattr(p, k) for k in _FILE_FIELDS}}, default=str) + "\n")

    pools = {k: ThreadPoolExecutor(n) for k, n in SCAN_POOLS.items()}
    jobs = [pools[k].submit(one, k, s) for k, s in board_list(paths)]
    for j in jobs:
        j.result()
    files["nearby"].write(json.dumps({"summary": st}) + "\n")
    for k, f in files.items():
        f.close()
        os.replace(names[k] + ".part", names[k])
    return st


def import_file(conn, path: str, fields=None) -> dict:
    """Load a scan file as that day's record. Boards not in `companies` are counted and skipped."""
    from .ats import Posting
    if fields is None:
        from .run import posting_fields as fields
    boards: dict[tuple[str, str, str], list] = {}
    summary = None
    with gzip.open(path, "rt", encoding="utf-8") as f:
        for line in f:
            r = json.loads(line)
            if "summary" in r:
                summary = r["summary"]
                continue
            m = match(r["p"]["title"])
            if not m:
                continue
            p = Posting(**r["p"])
            p.posted_at = datetime.fromisoformat(p.posted_at) if p.posted_at else None
            boards.setdefault((r["a"], r["s"], r["at"]), []).append((p, m))
    if summary is None:
        raise ValueError(f"{path}: no summary line, the scan did not finish")
    day = date.fromisoformat(summary["date"])
    cur = conn.cursor()
    cur.execute("select ats_type, ats_slug, id from companies")
    ids = {(a, s): i for a, s, i in cur.fetchall()}
    out = {"date": day.isoformat(), "seen": 0, "new": 0, "changed": 0, "unknown_boards": 0}
    for (a, s, at), hits in boards.items():
        if (a, s) not in ids:
            out["unknown_boards"] += 1
            continue
        for k, v in upsert(cur, ids[a, s], hits, fields, datetime.fromisoformat(at), day).items():
            out[k] += v
    cur.execute("""insert into nearby_imports (seen_at, source, boards_ok, boards_failed, jobs, unknown_boards)
                   values (%s, %s, %s, %s, %s, %s)""",
                (day, os.path.basename(path), summary["boards_ok"], summary["boards_failed"], out["seen"], out["unknown_boards"]))
    conn.commit()
    out["daily_rows"] = freeze_day(conn, day)
    return out


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan")
    s.add_argument("--out", required=True)
    s.add_argument("--boards", nargs="+", default=["data/commoncrawl_boards.csv", "data/companies_resolved.csv"])
    i = sub.add_parser("import")
    i.add_argument("files", nargs="+")
    z = sub.add_parser("freeze")
    z.add_argument("--date", type=date.fromisoformat, default=None)
    args = ap.parse_args()
    if args.cmd == "scan":
        print(json.dumps(scan(args.boards, args.out)))
        return
    import psycopg

    from . import db
    with psycopg.connect(db.dsn()) as conn:
        if args.cmd == "import":
            for path in sorted(args.files):          # oldest day first
                print(json.dumps(import_file(conn, path)))
        else:
            print(freeze_day(conn, args.date or datetime.now(timezone.utc).date()), "rows")


if __name__ == "__main__":
    main()
