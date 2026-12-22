"""Vendor vs adopter, industry, size and listing status for each employer (Dec 20 2026 work order, C9).

The adopter share of AI operations hiring (banks, insurers, retailers, hospitals hiring people to run AI,
not AI companies hiring for their own product) is the adoption signal analysts quote. Each employer
with at least one in-scope job is classified once from its own postings' "about us" text by Claude;
the answer is a new row in company_profiles (sql/013), never an update.

  python -m collector.company_kind [--limit N] [--redo]

Cost: about $0.005 per employer on Sonnet; counts toward the classifier's monthly cap
(CLASSIFIER_MONTHLY_CAP_USD): each row stores cost_usd, and the nightly adds it to the month's spend.
Stops when the month's total spend reaches the cap.
"""
from __future__ import annotations

import argparse
import json

import anthropic
import psycopg

from . import db
from .classify import MODEL, MONTHLY_CAP_USD, ClassifyError, client, cost_usd
from .spend import month_spend

VERSION = "c1-2026-12-20"
MAX_TEXT = 6000

SYSTEM = """You profile employers for aioperations.io, a dataset of US jobs whose work is running AI systems and
AI agents inside a business. You get an employer's name, its careers-site address and text from its job
postings. Classify the employer, not the job.

company_kind:
- ai_vendor: the company's main product or service is AI: models, AI agents, agent platforms, AI copilots,
  AI-native software whose value is the AI (e.g. Anthropic, Sierra, Decagon, Glean, Harvey).
- adopter: a business whose main product is not AI and that uses AI in its own operations: banks, insurers,
  retailers, hospitals, logistics, manufacturers, media, government, universities, and software companies
  whose core product is not AI (payroll, CRM, travel) even if they add AI features.
- ai_services: consultancies, agencies and integrators whose business is building or running AI for clients.
- staffing: recruiters and staffing agencies posting jobs on behalf of unnamed clients.
- unknown: the text does not let you tell.
sells_agents: true if the company's own product is AI agents or an agent platform; false otherwise; null if unknown.
industry_code: NAICS 2017 two-digit sector of the employer's main business (11, 21, 22, 23, 31-33 as "31",
  42, 44-45 as "44", 48-49 as "48", 51, 52, 53, 54, 55, 56, 61, 62, 71, 72, 81, 92). AI and software product
  companies are 51. industry_label: the sector name. industry_detail: 2-5 words (e.g. "regional bank").
size_bucket: employees, only if the postings state it or the company is well known enough that you are sure;
  else null. size_source: "posting" or "model_knowledge" or null.
is_public: true if its shares trade on a stock exchange, false if you are sure it is private, else null.
Never guess: prefer null and "unknown". confidence 0-1. reason: one short sentence."""

SCHEMA = {
    "type": "object",
    "properties": {
        "company_kind": {"type": "string", "enum": ["ai_vendor", "adopter", "ai_services", "staffing", "unknown"]},
        "sells_agents": {"type": ["boolean", "null"]},
        "industry_code": {"type": ["string", "null"]},
        "industry_label": {"type": ["string", "null"]},
        "industry_detail": {"type": ["string", "null"]},
        "size_bucket": {"anyOf": [{"type": "string", "enum": ["1-10", "11-50", "51-200", "201-1000", "1001-5000", "5000+"]},
                                  {"type": "null"}]},
        "size_source": {"anyOf": [{"type": "string", "enum": ["posting", "model_knowledge"]}, {"type": "null"}]},
        "is_public": {"type": ["boolean", "null"]},
        "confidence": {"type": "number"},
        "reason": {"type": "string"},
    },
    "required": ["company_kind", "sells_agents", "industry_code", "industry_label", "industry_detail",
                 "size_bucket", "size_source", "is_public", "confidence", "reason"],
    "additionalProperties": False,
}

# Employers with an in-scope job, by board company and (for VC/accelerator boards) the employer named in the posting.
TODO = """
with e as (
  select j.company_id, coalesce(case when c.is_aggregator then j.employer_name end, '') as employer,
         c.name, c.domain, c.ats_type, c.ats_slug, j.description_raw, j.first_seen
  from jobs j join companies c on c.id = j.company_id
  where j.in_scope)
select company_id, employer, name, domain, ats_type, ats_slug,
       (array_agg(description_raw order by first_seen desc))[1:2] as texts
from e
where %(redo)s or not exists (select 1 from company_profiles p
                              where p.company_id = e.company_id and p.employer_name = e.employer)
group by 1, 2, 3, 4, 5, 6
order by 1"""


def profile(name: str, site: str, texts: list[str]) -> dict:
    body = "\n\n---\n\n".join((t or "")[:MAX_TEXT // max(1, len(texts))] for t in texts)
    user = f"Employer: {name}\nCareers site: {site}\n\nText from its job postings:\n{body}"
    try:
        resp = client().messages.create(
            model=MODEL, max_tokens=1500,
            system=[{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}],
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
            messages=[{"role": "user", "content": user}])
    except anthropic.APIError as e:
        raise ClassifyError(str(e)[:200]) from e
    text = next((b.text for b in resp.content if b.type == "text"), None)
    if resp.stop_reason != "end_turn" or not text:
        raise ClassifyError(f"stop {resp.stop_reason}")
    out = json.loads(text)
    out["_cost"] = cost_usd(MODEL, resp.usage.input_tokens, resp.usage.output_tokens)
    return out


def site_of(ats_type: str, slug: str, domain: str | None) -> str:
    if domain:
        return domain
    return {"greenhouse": f"job-boards.greenhouse.io/{slug}", "lever": f"jobs.lever.co/{slug}",
            "ashby": f"jobs.ashbyhq.com/{slug}"}.get(ats_type, f"{ats_type}:{slug}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=400)
    ap.add_argument("--redo", action="store_true", help="re-profile employers that already have a profile")
    args = ap.parse_args()
    spent, done, failed = 0.0, 0, 0
    with psycopg.connect(db.dsn()) as conn:
        rows = conn.execute(TODO, {"redo": args.redo}).fetchall()[: args.limit]
        month = month_spend(conn)
        print(f"{len(rows)} employers to profile")
        for cid, employer, cname, domain, ats_type, slug, texts in rows:
            name = employer or cname
            if float(month) + spent >= MONTHLY_CAP_USD:
                print(f"monthly classifier cap ${MONTHLY_CAP_USD:.0f} reached; the rest waits")
                break
            try:
                out = profile(name, site_of(ats_type, slug, domain), [t for t in texts if t])
            except (ClassifyError, ValueError) as e:
                failed += 1
                print(f"  failed {name}: {e}")
                continue
            cost = out.pop("_cost")
            spent += cost
            conn.execute("""insert into company_profiles (company_id, employer_name, company_kind, sells_agents,
                              industry_code, industry_label, industry_detail, size_bucket, size_source, is_public,
                              confidence, reason, model, version, cost_usd)
                            values (%(cid)s, %(emp)s, %(company_kind)s, %(sells_agents)s, %(industry_code)s,
                              %(industry_label)s, %(industry_detail)s, %(size_bucket)s, %(size_source)s, %(is_public)s,
                              %(confidence)s, %(reason)s, %(model)s, %(version)s, %(cost)s)""",
                         {**out, "cid": cid, "emp": employer, "model": MODEL, "version": VERSION, "cost": cost})
            conn.commit()
            done += 1
            print(f"  {name[:40]:40s} {out['company_kind']:11s} {out['industry_code'] or '--':>3} "
                  f"{(out['industry_detail'] or '')[:30]:30s} public={out['is_public']}")
    print(f"profiled {done}, failed {failed}, cost ${spent:.2f}")


if __name__ == "__main__":
    main()
