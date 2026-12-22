"""Requirements extraction into a standard shape (Dec 20 2026 work order, C10).

From each in-scope posting: years of experience, degree, certifications, must-have vs nice-to-have tools,
skills, the "reports to" title, and whether the posting says this is the company's first such hire, a new
team or a growing team (the "first AI operations hire at this company" event). One row per extraction in
job_requirements (sql/014); a posting is read again only when its text changes.

Skills are then matched to ESCO, the EU's free skills vocabulary (https://esco.ec.europa.eu, public API, no
key), so the data joins with other labour-market datasets. A match is stored with its label for checking;
unmatched skills keep their name only. (Lightcast Open Skills needs a free account: later.)

  python -m collector.requirements [--limit N] [--no-esco]

Cost: about $0.01 per posting on Sonnet; shares the classifier's monthly cap.
"""
from __future__ import annotations

import argparse
import json
import re
import time

import anthropic
import psycopg
import requests
from psycopg.types.json import Jsonb

from . import db, scope
from .classify import MODEL, MONTHLY_CAP_USD, ClassifyError, client, cost_usd
from .spend import month_spend

VERSION = "r1-2026-12-20"
MAX_DESC = 9000

SYSTEM = """You extract the stated requirements of one job posting into a fixed shape. Copy what the posting says;
never infer what it does not say.
- years_min / years_max: years of experience asked for (e.g. "5+ years" -> 5, null). null if not stated.
- degree: the lowest degree named as required or preferred (none | associate | bachelor | master | phd | not_stated);
  degree_required: false if the posting accepts equivalent experience or calls the degree preferred.
- certifications: named certifications (e.g. "AWS Certified Machine Learning", "PMP"). [] if none.
- must_have_tools / nice_to_have_tools: named software, platforms, models, languages (n8n, Zapier, Salesforce,
  Python, SQL, Claude, OpenAI API, LangChain ...). Must-have = required/minimum qualifications; nice-to-have =
  preferred/bonus. Canonical product names, max 15 each.
- skills: up to 12 non-tool skills as short noun phrases in standard wording (e.g. "process improvement",
  "prompt engineering", "stakeholder management", "data analysis", "change management"), each with must
  true/false as above.
- reports_to: the title this role reports to, if stated; else null.
- team_signal: first_hire if the posting says this is the company's first person in this kind of role
  ("our first AI operations hire", "founding AI ops"); new_team if it builds a new team or function;
  growing_team if it says the team is growing/expanding; existing_team if it describes joining an
  established team; not_stated otherwise. team_evidence: the exact words (max 25 words), or null."""

SCHEMA = {
    "type": "object",
    "properties": {
        "years_min": {"type": ["number", "null"]}, "years_max": {"type": ["number", "null"]},
        "degree": {"type": "string", "enum": ["none", "associate", "bachelor", "master", "phd", "not_stated"]},
        "degree_required": {"type": ["boolean", "null"]},
        "certifications": {"type": "array", "items": {"type": "string"}},
        "must_have_tools": {"type": "array", "items": {"type": "string"}},
        "nice_to_have_tools": {"type": "array", "items": {"type": "string"}},
        "skills": {"type": "array", "items": {"type": "object", "properties": {
            "name": {"type": "string"}, "must": {"type": "boolean"}},
            "required": ["name", "must"], "additionalProperties": False}},
        "reports_to": {"type": ["string", "null"]},
        "team_signal": {"type": "string", "enum": ["first_hire", "new_team", "growing_team", "existing_team", "not_stated"]},
        "team_evidence": {"type": ["string", "null"]},
    },
    "required": ["years_min", "years_max", "degree", "degree_required", "certifications", "must_have_tools",
                 "nice_to_have_tools", "skills", "reports_to", "team_signal", "team_evidence"],
    "additionalProperties": False,
}

TODO = f"""
select j.id, j.title, j.description_raw, j.description_hash from jobs j
where {scope.DATASET_SQL} and coalesce(j.description_raw, '') <> ''
  and not exists (select 1 from job_requirements r where r.job_id = j.id
                  and r.description_hash is not distinct from j.description_hash)
order by j.closed_at is null desc, j.first_seen desc"""


def extract(title: str, desc: str) -> dict:
    try:
        resp = client().messages.create(
            model=MODEL, max_tokens=3000,
            system=[{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}],
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
            messages=[{"role": "user", "content": f"Title: {title}\n\nPosting:\n{(desc or '')[:MAX_DESC]}"}])
    except anthropic.APIError as e:
        raise ClassifyError(str(e)[:200]) from e
    text = next((b.text for b in resp.content if b.type == "text"), None)
    if resp.stop_reason != "end_turn" or not text:
        raise ClassifyError(f"stop {resp.stop_reason}")
    out = json.loads(text)
    out["_cost"] = cost_usd(MODEL, resp.usage.input_tokens, resp.usage.output_tokens)
    return out


# ---- ESCO matching ----------------------------------------------------------------------------
ESCO = "https://ec.europa.eu/esco/api/search"
_esco_cache: dict[str, dict | None] = {}


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9+#]+", " ", s.lower()).strip()


def esco_match(name: str, session: requests.Session) -> dict | None:
    """Best ESCO skill for a phrase, kept only when the label shares most of its words with the phrase."""
    key = _norm(name)
    if key in _esco_cache:
        return _esco_cache[key]
    hit = None
    for attempt in range(3):
        try:
            r = session.get(ESCO, params={"text": name, "type": "skill", "language": "en", "limit": 3}, timeout=30)
            if r.status_code == 200:
                for res in (r.json().get("_embedded") or {}).get("results", []):
                    label = res.get("title") or res.get("preferredLabel", {}).get("en", "")
                    a, b = set(key.split()), set(_norm(label).split())
                    if a and len(a & b) / len(a | b) >= 0.5:
                        hit = {"esco": res.get("uri"), "esco_label": label}
                        break
                break
        except requests.RequestException:
            time.sleep(3 * (attempt + 1))
    _esco_cache[key] = hit
    return hit


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=150)
    ap.add_argument("--no-esco", action="store_true")
    args = ap.parse_args()
    session = requests.Session()
    session.headers["User-Agent"] = "aioperations-dataset/1.0 (+https://aioperations.io/methodology)"
    spent = done = failed = 0
    with psycopg.connect(db.dsn()) as conn:
        month = month_spend(conn)
        rows = conn.execute(TODO).fetchall()[: args.limit]
        print(f"{len(rows)} postings to read")
        for jid, title, desc, dhash in rows:
            if month + spent >= MONTHLY_CAP_USD:
                print(f"monthly classifier cap ${MONTHLY_CAP_USD:.0f} reached; the rest waits")
                break
            try:
                out = extract(title, desc)
            except (ClassifyError, ValueError) as e:
                failed += 1
                print(f"  failed job {jid}: {e}")
                continue
            cost = out.pop("_cost")
            spent += cost
            skills = out["skills"]
            if not args.no_esco:
                for s in skills:
                    m = esco_match(s["name"], session)
                    if m:
                        s.update(m)
            conn.execute("""insert into job_requirements (job_id, description_hash, years_min, years_max, degree,
                              degree_required, certifications, must_have_tools, nice_to_have_tools, skills, reports_to,
                              team_signal, team_evidence, model, version, cost_usd)
                            values (%(jid)s, %(dh)s, %(years_min)s, %(years_max)s, %(degree)s, %(degree_required)s,
                              %(certifications)s, %(must_have_tools)s, %(nice_to_have_tools)s, %(sk)s, %(reports_to)s,
                              %(team_signal)s, %(team_evidence)s, %(model)s, %(version)s, %(cost)s)""",
                         {**out, "jid": jid, "dh": dhash, "sk": Jsonb(skills), "model": MODEL, "version": VERSION,
                          "cost": cost})
            conn.commit()
            done += 1
            print(f"  job {jid}: {out['years_min']}y {out['degree']} team={out['team_signal']} "
                  f"skills={len(skills)} esco={sum(1 for s in skills if s.get('esco'))}")
    print(f"read {done}, failed {failed}, cost ${spent:.2f}")


if __name__ == "__main__":
    main()
