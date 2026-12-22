"""Build the weekly email (Fridays) from the site feed: the week's new jobs and the numbers that moved.

Reads both from the database: today's board is the feed the website shows (site_feed), and last week's
board is rebuilt from the nightly snapshots with the same rule as the trends page (history.OPEN_ON_DAY).
Sending, and keeping each issue, is collector/send_weekly.py. This command only writes a preview.

Usage: python -m collector.weekly_email [--date 2027-01-08] [--poll-key first_ai_tool] [--feed site_jobs.json]
"""
from __future__ import annotations

import argparse
import html
import json
import os
import statistics
from collections import Counter
from datetime import date, timedelta

import psycopg
from psycopg.rows import dict_row

from . import db, history
from .export_jobs import site_row

SITE = "https://aioperations.io"
LEVELS = {"entry": "Entry", "mid": "Mid", "senior": "Senior", "manager": "Manager", "director": "Director"}
ROLES = {"specialist": "Specialist", "analyst": "Analyst", "engineer": "Engineer", "manager": "Manager", "lead": "Lead",
         "associate": "Associate", "head": "Head / Director", "agent_operator": "Agent operator",
         "automation_specialist": "Automation specialist", "other": "Other"}

# One poll per issue; answers are recorded on the site (/poll/) and the results go in the next issue.
POLLS = {
    "first_ai_tool": ("Which AI tool do you use most at work today?",
                      ["ChatGPT", "Claude", "Gemini", "Copilot", "Workflow tools (n8n, Make, Zapier)", "None yet"]),
    "move_reason": ("What would make you apply for an AI operations job this month?",
                    ["Higher pay", "Fully remote", "A clear career path", "Working with agents every day", "I'm not looking"]),
    "hiring_hardest": ("If you hire for AI operations: what is hardest to find?",
                       ["Hands-on agent experience", "Process / ops background", "Technical depth", "Pay expectations that fit", "I don't hire"]),
}


def load_feed(conn) -> dict:
    """The jobs feed exactly as the website shows it."""
    row = conn.execute("select feed from site_feed where id = 1").fetchone()
    if not row:
        raise SystemExit("site_feed is empty; run the collector and collector.export_jobs first")
    return row[0]


def load_last_week(conn, day: date) -> list[dict] | None:
    """The operations jobs that were on the board a week before `day`. When nothing was collected on that
    exact day, the closest earlier night counts, up to two days back. None when there is no such night."""
    week_ago = day - timedelta(days=7)
    night = conn.execute("select max(seen_at) from job_snapshots where seen_at between %s and %s",
                         (week_ago - timedelta(days=2), week_ago)).fetchone()[0]
    if night is None:
        return None
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(f"""select b.*, c.name as company_name, c.ats_slug, c.ats_type
                        from ({history.OPEN_ON_DAY}) b join companies c on c.id = b.company_id""", {"d": night})
        return [site_row(r) for r in cur.fetchall()]


def mid(j: dict) -> float | None:
    lo, hi = j.get("smin"), j.get("smax")
    if (lo is None and hi is None) or (j.get("sp") or "year") != "year":
        return None
    lo, hi = lo if lo is not None else hi, hi if hi is not None else lo
    return (lo + hi) / 2


def money(n: float) -> str:
    return f"${round(n / 1000)}K" if n >= 1000 else f"${n:,.0f}"


def salary(j: dict) -> str:
    lo, hi = j.get("smin"), j.get("smax")
    if lo is None and hi is None:
        return ""
    lo, hi = lo if lo is not None else hi, hi if hi is not None else lo
    s = money(lo) if lo == hi else f"{money(lo)}–{money(hi)}"
    return s + (f" / {j['sp']}" if j.get("sp") and j["sp"] != "year" else "")


def where(j: dict) -> str:
    loc = ", ".join(x for x in (j.get("city"), j.get("st")) if x) or ("United States" if j.get("rm") == "remote" else (j.get("loc") or "US"))
    return loc + (" · Remote" if j.get("rm") == "remote" else " · Hybrid" if j.get("rm") == "hybrid" else "")


def stats(jobs: list[dict]) -> dict:
    mids = [m for m in map(mid, jobs) if m is not None]
    # roles = employer + normalized title (export field rk, collector/scope.role_key): the headline number
    return {"open": len(jobs), "roles": len({j.get("rk") or j["id"] for j in jobs}), "companies": len({j["c"] for j in jobs}),
            "median": statistics.median(mids) if mids else 0, "n_pay": len(mids),
            "remote": sum(1 for j in jobs if j.get("rm") == "remote"),
            "tools": Counter(t for j in jobs for t in j.get("tools", []))}


def delta(now: float, before: float | None, fmt=lambda v: f"{v:,.0f}") -> str:
    if before is None:
        return ""
    d = now - before
    return " (no change)" if d == 0 else f" ({'+' if d > 0 else '−'}{fmt(abs(d))} vs last week)"


def build(day: date, poll_key: str, feed: dict, last_week: list[dict] | None, first_issue: bool) -> tuple[str, dict]:
    # Operations track only (scope decision Dec 19, 2026); engineering jobs have their own tab on the site.
    jobs = [j for j in feed["jobs"] if j.get("tr", "ops") == "ops"]
    s = stats(jobs)
    p = stats(last_week) if last_week else None
    since = (day - timedelta(days=7)).isoformat()
    new = sorted([j for j in jobs if (j.get("first") or "") > since], key=lambda j: (mid(j) or 0), reverse=True)
    if first_issue:   # nobody has had an email yet, so it lists the whole board and says so
        new = sorted(jobs, key=lambda j: (mid(j) or 0), reverse=True)
    closed = None
    if last_week:
        ids = {j["id"] for j in jobs}
        closed = [j for j in last_week if j["id"] not in ids]
    top_tools = s["tools"].most_common(5)
    q, answers = POLLS[poll_key]
    meta_title = (f"{s['roles']} AI operations roles open in the US ({s['open']} postings)" if first_issue
                  else f"{len(new)} new AI operations jobs this week")
    issue_date = day.strftime("%B %-d, %Y")

    e = html.escape
    rows = []
    for j in new[:25]:
        url = f"{SITE}/jobs/{j['s']}/?utm_source=weekly&utm_medium=email"
        rows.append(
            f'<tr><td style="padding:12px 0;border-bottom:1px solid #e7e2d6;">'
            f'<a href="{e(url)}" style="color:#16181b;font-weight:600;text-decoration:none;font-size:15px;">{e(j["t"])}</a><br>'
            f'<span style="color:#6f6c64;font-size:13px;">{e(j["c"])} · {e(where(j))} · {e(LEVELS.get(j.get("lv"), ""))}</span></td>'
            f'<td style="padding:12px 0 12px 12px;border-bottom:1px solid #e7e2d6;text-align:right;white-space:nowrap;'
            f'font-family:Menlo,monospace;font-size:13px;color:#1e6b52;">{e(salary(j)) or "<span style=\"color:#9a968c\">not posted</span>"}</td></tr>')
    more = len(new) - 25
    numbers = [
        ("Open AI operations roles", f"{s['roles']} ({s['open']} postings)", delta(s["roles"], p and p["roles"])),
        ("Companies hiring", f"{s['companies']}", delta(s["companies"], p and p["companies"])),
        ("Median posted salary", money(s["median"]), delta(s["median"], p and p["median"], money) + f" · n={s['n_pay']}"),
        ("Fully remote", f"{round(100 * s['remote'] / s['open']) if s['open'] else 0}%", ""),
    ]
    num_html = "".join(
        f'<tr><td style="padding:8px 0;border-bottom:1px solid #e7e2d6;color:#3d4046;font-size:14px;">{e(k)}</td>'
        f'<td style="padding:8px 0;border-bottom:1px solid #e7e2d6;text-align:right;font-family:Menlo,monospace;font-size:15px;">'
        f'{e(v)}<span style="color:#6f6c64;font-size:12px;">{e(d)}</span></td></tr>' for k, v, d in numbers)
    poll_html = "".join(
        f'<a href="{e(SITE)}/poll/?q={e(poll_key)}&amp;a={i}&amp;d={day.isoformat()}" style="display:block;margin:0 0 8px;padding:10px 14px;'
        f'border:1px solid #d9d4c7;background:#fffdf8;color:#16181b;text-decoration:none;font-size:14px;">{e(a)}</a>'
        for i, a in enumerate(answers))
    if first_issue:
        lead = f"This is the first issue, so it starts with the whole record: {len(new)} open AI operations jobs in the US. "
    elif new:
        lead = (f"{len(new)} AI operations jobs entered the record since {(day - timedelta(days=7)).strftime('%B %-d')} "
                "(first seen in an employer's feed this week). ")
    else:
        lead = "No new AI operations jobs entered the record this week. "
    tops = [j.get("smax") or j.get("smin") for j in new if mid(j)]
    if tops:
        lead += f"Top of the highest posted range: {money(max(tops))} a year."
    lead = e(lead)
    closed_line = (f"<p style=\"margin:12px 0 0;font-size:13px;color:#6f6c64;\">{len(closed)} jobs closed this week "
                   f"(left their employer's feed). They stay in the record.</p>") if closed else ""
    body = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>AI operations jobs, week of {e(issue_date)}</title></head>
<body style="margin:0;background:#f6f4ee;font-family:Helvetica,Arial,sans-serif;color:#16181b;">
<div style="max-width:620px;margin:0 auto;padding:28px 22px;">
<p style="margin:0 0 6px;font-family:Menlo,monospace;font-size:12px;color:#6f6c64;letter-spacing:.06em;text-transform:uppercase;">aioperations.io · weekly · {e(issue_date)}</p>
<h1 style="margin:0 0 14px;font-family:Georgia,serif;font-weight:500;font-size:30px;line-height:1.15;">{e(meta_title)}</h1>
<p style="margin:0 0 22px;font-size:16px;line-height:1.5;color:#3d4046;">{lead}</p>
<h2 style="margin:24px 0 4px;font-size:12px;letter-spacing:.07em;text-transform:uppercase;border-bottom:2px solid #16181b;padding-bottom:6px;">The numbers</h2>
<table width="100%" cellspacing="0" cellpadding="0" style="border-collapse:collapse;">{num_html}</table>
<p style="margin:10px 0 0;font-size:13px;color:#6f6c64;">Most-named tools in open jobs: {e(", ".join(f"{t} ({n})" for t, n in top_tools))}.</p>{closed_line}
<h2 style="margin:28px 0 4px;font-size:12px;letter-spacing:.07em;text-transform:uppercase;border-bottom:2px solid #16181b;padding-bottom:6px;">{"Open jobs" if first_issue else "New this week"}, highest posted pay first</h2>
<table width="100%" cellspacing="0" cellpadding="0" style="border-collapse:collapse;">{''.join(rows)}</table>
{f'<p style="margin:12px 0 0;font-size:14px;"><a href="{SITE}/?utm_source=weekly&amp;utm_medium=email" style="color:#c8461b;">+ {more} more on the board</a></p>' if more > 0 else ''}
<h2 style="margin:30px 0 10px;font-size:12px;letter-spacing:.07em;text-transform:uppercase;border-bottom:2px solid #16181b;padding-bottom:6px;">One question</h2>
<p style="margin:0 0 12px;font-size:16px;">{e(q)}</p>{poll_html}
<p style="margin:4px 0 0;font-size:13px;color:#6f6c64;">One click answers. Results in next week's email.</p>
<p style="margin:30px 0 0;padding-top:16px;border-top:1px solid #d9d4c7;font-size:12px;line-height:1.5;color:#6f6c64;">
Collected from employers' own job feeds ({feed['companies_tracked']:,} companies read nightly). Salaries are only what employers posted; medians use the midpoint of each annual range.
<a href="{SITE}/methodology/" style="color:#6f6c64;">Method</a> · <a href="{SITE}/salaries/" style="color:#6f6c64;">Salaries</a> ·
<a href="{SITE}/report-your-offer/" style="color:#6f6c64;">Report an offer</a><br>
You get this because you signed up at aioperations.io. {{{{unsubscribe}}}}</p>
</div></body></html>"""
    meta = {"date": day.isoformat(), "subject": f"{meta_title} · median pay {money(s['median'])}",
            "new_jobs": len(new), "open": s["open"], "roles": s["roles"], "companies": s["companies"], "median": s["median"],
            "closed": len(closed) if closed is not None else None, "poll": poll_key, "first_issue": first_issue}
    return body, meta


def next_friday(d: date) -> date:
    return d + timedelta(days=(4 - d.weekday()) % 7)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="Issue date (default: next Friday)")
    ap.add_argument("--poll-key", default="first_ai_tool", choices=sorted(POLLS))
    ap.add_argument("--feed", help="Preview from a saved feed file instead of the database (as a first issue)")
    ap.add_argument("--outdir", default="data/email")
    args = ap.parse_args()
    day = date.fromisoformat(args.date) if args.date else next_friday(date.today())
    if args.feed:
        with open(args.feed) as f:
            feed, last_week, first = json.load(f), None, True
    else:
        with psycopg.connect(db.dsn()) as conn:
            feed, last_week = load_feed(conn), load_last_week(conn, day)
            first = conn.execute("select not exists (select 1 from email_issues where status = 'sent')").fetchone()[0]
    body, meta = build(day, args.poll_key, feed, last_week, first)
    os.makedirs(args.outdir, exist_ok=True)
    with open(os.path.join(args.outdir, f"issue_{day.isoformat()}.html"), "w") as f:
        f.write(body)
    print(json.dumps(meta))


if __name__ == "__main__":
    main()
