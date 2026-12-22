"""The website's feed for one nearby group: today, forward deployed engineer (aioperations.io/forward-deployed-engineer/).

Runs after the nightly collection and writes one public row to nearby_feed (sql/018). It reads only the nearby_*
tables, and the site keeps it apart from the AI operations feed, so neither can change the other's numbers.
Posting texts are used for the counts in `asks` and are not published.

  python -m collector.nearby_feed [--recount] [--print]
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
from collections import Counter
from datetime import date, datetime, timezone

from . import counting, rules, scope
from .nearby import RULES_VERSION, day_jobs, employer, freeze_day

GROUPS = ("forward_deployed",)          # groups that have pages on the site

# What the postings ask for: term -> pattern, counted once per posting. Vendors' own names are left out, because
# an OpenAI posting names OpenAI whatever the job needs.
ASKS = {
    "Python": r"\bpython\b", "SQL": r"\bsql\b", "TypeScript or JavaScript": r"\btypescript\b|\bjavascript\b",
    "Java": r"\bjava\b", "C++": r"\bc\+\+", "React": r"\breact\b", "AWS": r"\baws\b", "Azure": r"\bazure\b",
    "Google Cloud": r"\bgcp\b|\bgoogle cloud\b", "Kubernetes": r"\bkubernetes\b|\bk8s\b", "Docker": r"\bdocker\b",
    "Terraform": r"\bterraform\b", "APIs": r"\bapis?\b", "AI agents": r"\bagents?\b|\bagentic\b",
    "LLMs": r"\bllms?\b|\blarge language models?\b", "Evals": r"\bevals?\b|\bevaluation (?:framework|suite|harness)",
    "Prompting": r"\bprompt(?:s|ing| engineering)?\b", "RAG": r"\brag\b|\bretrieval[- ]augmented\b",
    "MCP": r"\bmcp\b|\bmodel context protocol\b", "Fine-tuning": r"\bfine[- ]?tun",
}
TERMS = {                                # how the postings describe the job
    "customers": r"\bcustomers?\b|\bclients?\b", "production": r"\bproduction\b", "travel": r"\btravel",
    "embedded": r"\bembed(?:s|ded|ding)?\b", "prototype": r"\bprototyp|\bproofs?[- ]of[- ]concept\b|\bpocs?\b",
    "clearance": r"\bsecurity clearance\b|\bts/sci\b|\bsecret clearance\b|\bactive clearance\b", "equity": r"\bequity\b",
}
_ASKS = {k: re.compile(v, re.I) for k, v in ASKS.items()}
_TERMS = {k: re.compile(v, re.I) for k, v in TERMS.items()}
LEVELS = (                               # from the title only; first match wins
    ("early", re.compile(r"\b(intern(?:ship)?|new grad(?:uate)?|graduate|entry[\s-]level|junior|jr)\b", re.I)),
    ("lead", re.compile(r"\b(manager|head|director|vp|vice president)\b", re.I)),
    ("senior", re.compile(r"\b(senior|sr|staff|principal|lead)\b", re.I)),
)
AGE_BUCKETS = ((7, "Up to 7 days"), (30, "8 to 30 days"), (90, "31 to 90 days"), (180, "91 to 180 days"), (None, "Over 180 days"))


def level(title: str) -> str:
    return next((k for k, rx in LEVELS if rx.search(title)), "none")


def _num(v):
    return None if v is None else round(float(v))


def _day(v) -> date | None:
    return v.date() if isinstance(v, datetime) else v


CITY = {"nyc": "New York", "new york city": "New York", "sf": "San Francisco", "san francsisco": "San Francisco",
        "seatle": "Seattle", "washington dc": "Washington", "washington d.c.": "Washington", "washington d.c": "Washington"}
_NOT_CITY = re.compile(r"\d|\b(?:anywhere|united states|usa|headquarters|office|district of columbia)\b", re.I)
_STATE_NAME = {v: k for k, v in rules.NAME_TO_CODE.items()}


def city(name: str | None) -> str | None:
    """One spelling per city: feeds write "NYC", "new york" and "Hybrid - New York" for the same place."""
    n = re.sub(r"^(?:hybrid|remote|on-?site)\s*[-–:]\s*", "", (name or "").strip(), flags=re.I)
    n = re.split(r"\s+[/–-]\s+", n)[0].strip()
    if not n or _NOT_CITY.search(n):
        return None
    return CITY.get(n.lower(), n.title() if n.islower() else n)


def place(j: dict) -> tuple[str | None, str | None]:
    """(city, state) as they belong together. In "Chicago, Illinois; San Francisco, CA" the parser takes the first city
    and the first two-letter state, so the state written next to the city, or the city's own state, goes first."""
    name, st, raw = city(j["city"]), j["state"], j["location_raw"] or ""
    if name:
        m = re.search(re.escape(name) + r",\s*(" + "|".join([*rules.STATES, *map(re.escape, rules.NAME_TO_CODE)]) + r")\b", raw, re.I)
        own = m and (m.group(1).upper() if len(m.group(1)) == 2 else rules.NAME_TO_CODE[m.group(1).lower()])
        home = rules.CITY_TO_STATE.get(name.lower())
        if own and home and m.group(1).lower() in ("new york", "washington"):
            own = None                                           # "San Francisco, New York" lists two cities
        st = own or home or st
        if name.lower() == _STATE_NAME.get(st) and name not in ("New York", "Washington"):
            name = None                                          # "Virginia, United States" is a state
    return name, st


def job_row(j: dict) -> dict:
    town, st = place(j)
    out = {
        "t": j["title"].strip(), "c": employer(j), "u": j["source_url"], "lv": level(j["title"]),
        "city": town, "st": st, "rm": j["remote"], "loc": j["location_raw"],
        "smin": _num(j["salary_min"]), "smax": _num(j["salary_max"]), "sp": j["salary_period"], "cur": None if j["salary_currency"] == "USD" else j["salary_currency"],
        "posted": (d := _day(j["posted_at"])) and d.isoformat(), "rk": scope.role_key(employer(j), None, j["title"]),
    }
    if out["city"] or out["st"]:
        out.pop("loc")
    return {k: v for k, v in out.items() if v not in (None, "")}


def asks(jobs: list[dict], patterns) -> dict:
    """term -> [postings, companies] that name it."""
    out = {}
    for k, rx in patterns.items():
        hit = [j for j in jobs if rx.search(f"{j['title']}\n{j['description_raw'] or ''}")]
        out[k] = [len(hit), len({employer(j) for j in hit})]
    return out


def ages(jobs: list[dict], d: date) -> dict:
    days = [max(0, (d - p).days) for j in jobs if (p := _day(j["posted_at"]))]
    buckets, low = [], -1
    for top, label in AGE_BUCKETS:
        buckets.append([label, sum(1 for x in days if x > low and (top is None or x <= top))])
        low = top
    return {"n": len(days), "median": round(statistics.median(days)) if days else None, "buckets": buckets}


def snapshot(us: list[dict], d: date) -> dict:
    """Everything the pages say about one day, from that day's US postings."""
    jobs = sorted((job_row(j) for j in us), key=lambda r: (r.get("posted", ""), r["c"], r["t"]), reverse=True)
    mids = [m for m in map(counting.annual_mid, us) if m is not None]
    return {
        "as_of": d.isoformat(),
        "headline": {
            "open_jobs": len(us), "open_roles": len({r["rk"] for r in jobs}), "companies_hiring": len({r["c"] for r in jobs}),
            "remote_jobs": sum(1 for j in us if j["remote"] == "remote"),
            "median_pay": round(statistics.median(mids)) if mids else None, "with_salary": len(mids),
        },
        "asks": asks(us, _ASKS), "terms": asks(us, _TERMS), "ages": ages(us, d),
        "states": dict(Counter(r["st"] for r in jobs if "st" in r).most_common()), "jobs": jobs,
    }


SERIES = ("open_jobs", "open_roles", "companies_hiring", "median_pay", "remote_jobs", "new_jobs", "closed_jobs")


def coverage(cur) -> dict[date, int]:
    """Boards read at least once with these title rules, by the end of each day. Quiet boards are read weekly and a
    night can run out of time, so this, not one night's reads, is how much of the market a day's number covers."""
    cur.execute("select first_read as d, count(*) as n from nearby_boards group by 1 order by 1")
    out, total = {}, 0
    for r in cur.fetchall():
        total += r["n"]
        out[r["d"]] = total
    return out


def record_start(cov: dict[date, int]) -> date | None:
    """First day that covers 90% of the boards read so far. Before it the count still grows because more boards are
    being read for the first time, which would look like hiring growth."""
    return next((d for d, n in sorted(cov.items()) if n >= 0.9 * max(cov.values())), None)


def series(cur, group: str, cov: dict[date, int]) -> tuple[dict, list]:
    """The daily record from the first day of full coverage, and the days before it. The two are never joined in one
    line: the jump between them is coverage, not hiring."""
    start = record_start(cov)
    cur.execute("""select date, metric, value from nearby_daily where value is not null and dim = ''
                   and (group_key = %s or (group_key = 'all' and metric = 'boards_read')) order by date""", (group,))
    days: dict[date, dict] = {}
    for r in cur.fetchall():
        days.setdefault(r["date"], {})[r["metric"]] = float(r["value"])
    days = {d: v for d, v in days.items() if "open_jobs" in v}
    for d, v in days.items():
        v["boards_read"] = max((n for x, n in cov.items() if x <= d), default=v.get("boards_read"))
    full = [d for d in days if start and d >= start]
    early = [{"date": d.isoformat(), "boards_read": _num(days[d]["boards_read"]), "open_jobs": _num(days[d]["open_jobs"]),
              "median_pay": _num(days[d].get("median_pay"))} for d in days if d not in full]
    out = {"dates": [d.isoformat() for d in full]}
    for m in (*SERIES, "boards_read"):
        out[m] = [_num(days[d].get(m)) for d in full]
    for m in ("new_jobs", "closed_jobs"):        # on the first day every job was already there
        out[m][:1] = [None] * len(out[m][:1])
    return out, early


def pay_changes(cur, group: str) -> list[dict]:
    """Edits to the posted range of a job already recorded, newest first."""
    cur.execute("""select v.job_id, v.changed_at::date as day, v.field, v.old_value, v.new_value, j.title, c.name as company_name, c.ats_slug
                   from nearby_versions v join nearby_jobs j on j.id = v.job_id join companies c on c.id = j.company_id
                   where v.field in ('salary_min', 'salary_max') and j.group_key = %s and j.fit = 'role' and j.us_eligible
                     and coalesce(j.salary_period, 'year') = 'year' and coalesce(j.salary_currency, 'USD') = 'USD'
                   order by v.changed_at desc, v.job_id""", (group,))
    out: dict[tuple, dict] = {}
    for r in cur.fetchall():
        e = out.setdefault((r["day"], r["job_id"]), {"date": r["day"].isoformat(), "title": r["title"], "company": employer(r)})
        e[r["field"][7:]] = [_num(r["old_value"]), _num(r["new_value"])]
    return list(out.values())


def closed(cur, group: str) -> dict:
    cur.execute("""select (last_seen::date - least(coalesce(posted_at, first_seen), first_seen)::date) as days from nearby_jobs
                   where group_key = %s and fit = 'role' and us_eligible and closed_at is not null""", (group,))
    days = [r["days"] for r in cur.fetchall()]
    return {"n": len(days), "median": round(statistics.median(days)) if days else None}


def build(conn, group: str) -> dict | None:
    from psycopg.rows import dict_row
    cur = conn.cursor(row_factory=dict_row)
    cur.execute("select max(date) as d from nearby_daily where group_key = %s and metric = 'open_jobs' and value is not null", (group,))
    d = cur.fetchone()["d"]
    if d is None:
        return None
    mine = [j for j in day_jobs(cur, d) if j["group_key"] == group]
    cov = coverage(cur)
    s, early = series(cur, group, cov)
    return {
        "group": group, "rules": RULES_VERSION, "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "boards_read": (s["boards_read"] or [early[-1]["boards_read"]])[-1],
        "location_unknown": sum(1 for j in mine if j["us_eligible"] is None),
        **snapshot([j for j in mine if j["us_eligible"]], d),
        "series": s, "early": early, "pay_changes": pay_changes(cur, group)[:50], "closed": closed(cur, group),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--print", action="store_true", help="print the feed instead of saving it")
    ap.add_argument("--recount", action="store_true", help="first count every recorded day again (after a change to the counting)")
    args = ap.parse_args()
    import psycopg
    from psycopg.types.json import Jsonb

    from . import db
    with psycopg.connect(db.dsn()) as conn:
        if not conn.execute("select to_regclass('public.nearby_feed') is not null").fetchone()[0]:
            print("sql/018_nearby_feed.sql not applied yet; skipping")
            return
        if args.recount:
            for (d,) in conn.execute("select distinct date from nearby_daily order by 1").fetchall():
                print(f"nearby_daily {d}: {freeze_day(conn, d)} rows")
        for g in GROUPS:
            feed = build(conn, g)
            if feed is None:
                print(f"nearby_feed {g}: no day recorded yet")
            elif args.print:
                print(json.dumps(feed))
            else:
                conn.execute("""insert into nearby_feed (group_key, generated_at, feed) values (%s, now(), %s)
                                on conflict (group_key) do update set generated_at = now(), feed = excluded.feed""", (g, Jsonb(feed)))
                conn.commit()
                print(f"nearby_feed {g}: {feed['headline']}, {len(feed['series']['dates'])} day(s)")


if __name__ == "__main__":
    main()
