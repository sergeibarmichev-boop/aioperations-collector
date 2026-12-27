"""One definition of "in the dataset" and "in the headline numbers", used by every reader.

Scope decision (Dec 19, 2026, after the first day's review of 123 open jobs):

* The dataset keeps two tracks.
  - operations  : people who run, deploy, adopt, supervise or improve AI inside a business function
                  (AI Operations Specialist / Analyst / Engineer / Manager / Lead, Agent Operator, AI Deployment
                  or Enablement roles, AI Automation Specialist, Head of AI Operations ...). This is the
                  profession aioperations.io is the record of. Headline numbers, the Hiring Index, the salary
                  pages and the weekly email use this track only.
  - engineering : software / AI engineers whose job is to build agents or agentic systems (Agentic AI Engineer,
                  Forward Deployed Engineer, Staff Engineer Agentic Applications ...). Kept and shown in their own
                  tab, never mixed into the operations numbers.
* A job reaches the site only when its classifier confidence is at least MIN_CONFIDENCE, or a person reviewed it
  and kept it (a 'keep' or 'move_track' row in scope_reviews). The classifier's confidence is never overwritten
  by a review. Everything below the bar stays in the database for the record.

The SQL fragments assume the jobs table is aliased `j`.
"""
from __future__ import annotations

import re

MIN_CONFIDENCE = 0.8

OPERATIONS_FAMILIES = ("specialist", "analyst", "engineer", "manager", "lead", "associate", "head",
                       "agent_operator", "automation_specialist", "other")
ENGINEERING_FAMILIES = ("agentic_engineer",)
ALL_FAMILIES = OPERATIONS_FAMILIES + ENGINEERING_FAMILIES

# In the dataset and on the site (either track).
REVIEWED_KEEP_SQL = ("exists (select 1 from scope_reviews r where r.job_id = j.id "
                     "and r.decision in ('keep', 'move_track'))")
DATASET_SQL = (f"j.in_scope is true and j.us_eligible is not false "
               f"and (coalesce(j.confidence, 1) >= {MIN_CONFIDENCE} or {REVIEWED_KEEP_SQL})")
# The headline track.
OPERATIONS_SQL = f"{DATASET_SQL} and coalesce(j.role_family, 'other') <> 'agentic_engineer'"
ENGINEERING_SQL = f"{DATASET_SQL} and j.role_family = 'agentic_engineer'"


# ATS types used mostly by large employers (banks, insurers, health systems, logistics). The Greenhouse /
# Lever / Ashby boards are mostly startups and scale-ups. Reported as a share in the weekly numbers.
ENTERPRISE_ATS = ("workday", "smartrecruiters", "workable", "recruitee")

_PARENS = re.compile(r"\s*[\(\[][^\)\]]*[\)\]]")
_SPACE = re.compile(r"[^a-z0-9]+")


def role_key(company: str, title_normalized: str | None, title: str | None = None) -> str:
    """One open *role* = one (employer, normalized title). Multi-location copies of one requisition
    (Chime x3, SpaceX x4, Writer x3 on Dec 19, 2026) share a key; the site counts roles for the headline
    and shows the number of locations on the row. "Ops" and "operations" are one word here: the stored title
    of one Fictiv role was shortened in one city and written out in the other. Same rule in the theme (aio_role_key)."""
    t = (title_normalized or title or "").lower()
    t = _PARENS.sub(" ", t)
    t = re.sub(r"\bops\b", "operations", _SPACE.sub(" ", t).strip())
    return (company or "").lower().strip() + "|" + t


def track(role_family: str | None) -> str:
    """'eng' for the engineering track, 'ops' for everything else."""
    return "eng" if role_family in ENGINEERING_FAMILIES else "ops"
