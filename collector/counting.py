"""The counting rules: one versioned definition behind every headline number.

Frozen Dec 22, 2026 as version 1. The site feed (export_jobs), the daily record (history) and the Hiring Index
(index_snapshot) all count through this module, so two pages can only differ when they show different days.

To change a rule: raise RULES_VERSION, add a line to CHANGES, and add the same line to the "Counting rules"
section of aioperations.io/methodology/. Days already recorded keep the version they were counted with.

Version 1
  Open job (posting)  A posting in the operations track (scope.OPERATIONS_SQL) that the collector has recorded and
                      not closed. It closes after its company's feed was read on 3 separate days without it, so one
                      failed or incomplete read never makes a job vanish.
  Open role           One employer + one normalized title. The same role posted in three cities is one role and
                      three postings. This is the headline number.
  Company hiring      One employer with at least one open posting. On investor boards that is the portfolio
                      company, not the board.
  Median pay          Median midpoint of employer-posted annual US dollar ranges. Hourly pay, other currencies and
                      midpoints outside $20K-$1M are left out.
  A day               Exists only when the collector ran that day. Missed days stay missing.
"""
from __future__ import annotations

import re
import statistics

from . import scope

RULES_VERSION = 1
RULES_SINCE = "2026-12-22"
CHANGES = {
    1: "First frozen version. Dec 20, 2026 was re-counted under it: 89 postings instead of 58, because a run on "
       "older code had left out 30 reviewed jobs and one job missing from a single night's read.",
}

# Errors in the data that were put right later. The rules did not change, so the version stays; the days were counted again.
CORRECTIONS = {
    "2026-12-22": "Dec 19, 20 and 22 were counted again. 229 company boards had been tracked twice under different letter "
                  "case (two operations postings on Dec 20 and 22 were copies). A posting that does not state its work "
                  "arrangement had been recorded as on-site; it is now 'not stated'. Pay on postings that list several "
                  "places is now the range for the job's own place.",
    "2026-12-26": "Eight postings labelled US by their employer's feed are for work in another country and left the US counts: one "
                  "engineering-track posting in Canada (Dec 24 and 25 counted again), and in the nearby titles two in Canada "
                  "(one is the same posting) and six under Washington, D.C. whose text places the job in Germany, Japan or "
                  "South Korea (every recorded day counted again). The AI operations numbers did not change.",
    "2026-12-27": "Virginia, Maine and Connecticut were missing from the states whose law requires pay in the posting. That changed no job, "
                  "role or pay number. Hiring Index #0 had no job in those three states. One role posted in two cities (Fictiv, "
                  "AI Ops Engineer) had been counted as two on every recorded day; open roles are one lower. "
                  "From this day a tool written two ways (MCP and Model Context Protocol, AWS Bedrock and Amazon Bedrock) is counted "
                  "under one name; earlier days keep the tool names they were counted with.",
}

# Open at the end of day %(d)s. Same rule as the site feed's "closed_at is null", applied to a past day.
OPEN_ON_DAY_SQL = "j.first_seen::date <= %(d)s and (j.closed_at is null or j.closed_at::date > %(d)s)"

UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-")


# Names the job boards give in a form the company does not use itself.
NAME_FIX = {"abbvie": "AbbVie", "formenergy": "Form Energy", "raft company website": "Raft", "n8n": "n8n"}


def display_name(name: str | None, slug: str | None) -> str:
    """Company name for the site. Falls back to a tidied ATS slug when no real name is known yet."""
    shown = _display_name(name, slug)
    return NAME_FIX.get(shown.lower(), shown)


def _display_name(name: str | None, slug: str | None) -> str:
    name = (name or "").strip()
    if name and name != slug:
        return re.sub(r"\s*\((ashby|lever|greenhouse)\)$", "", name, flags=re.I)
    if not slug or UUID.match(slug):
        return "Undisclosed company"
    s = re.sub(r"[-_]+", " ", slug.split("|")[0])  # a Workday slug is "tenant|wdN|site"
    s = re.sub(r"\b(inc|llc|ltd|co|hq|careers|jobs)\b", "", s, flags=re.I).strip()
    return " ".join(w.upper() if len(w) <= 2 else w.capitalize() for w in s.split()) or slug


def employer(j: dict) -> str:
    """The hiring company: named in the posting on investor boards, otherwise the board's own company."""
    return (j.get("employer_name") or "").strip() or display_name(j.get("company_name"), j.get("ats_slug"))


def role_key(j: dict) -> str:
    return scope.role_key(employer(j), j.get("title_normalized"), j.get("title"))


def annual_mid(j: dict) -> float | None:
    """Midpoint of a posted annual range in USD, or None."""
    lo, hi = j.get("salary_min"), j.get("salary_max")
    if lo is None and hi is None:
        return None
    if (j.get("salary_period") or "year") != "year" or (j.get("salary_currency") or "USD") != "USD":
        return None
    lo, hi = float(lo if lo is not None else hi), float(hi if hi is not None else lo)
    mid = (lo + hi) / 2
    return mid if 20000 <= mid <= 1_000_000 else None


def headline(jobs: list[dict]) -> dict:
    """The headline numbers for a list of open operations-track jobs (rows of the jobs table + company_name)."""
    n = len(jobs)
    mids = [m for m in map(annual_mid, jobs) if m is not None]
    remote = sum(1 for j in jobs if j.get("remote") == "remote")
    return {
        "open_jobs": n,
        "open_roles": len({role_key(j) for j in jobs}),
        "companies_hiring": len({employer(j) for j in jobs}),
        "median_pay": round(statistics.median(mids)) if mids else None,
        "with_salary": len(mids),
        "pay_posted_share": round(100 * len(mids) / n, 1) if n else None,
        "remote_share": round(100 * remote / n, 1) if n else None,
    }
