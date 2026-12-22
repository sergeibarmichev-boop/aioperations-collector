"""Claude classification of pre-filtered jobs: in-scope, role family, level, US eligibility, tools, salary.

Only titles that pass rules.prefilter() reach this, so volume (and cost) stays small:
roughly 10-40 new jobs a night at about $0.01 each on Sonnet 5.5.
A hard monthly cap (CLASSIFIER_MONTHLY_CAP_USD, default $15) stops classification when reached;
unclassified jobs wait in the backlog for the next month.
"""
from __future__ import annotations

import json
import os

import anthropic

MODEL = os.environ.get("CLASSIFIER_MODEL", "claude-sonnet-5-5")
# $ per million tokens (input, output), checked Dec 19, 2026. Used for the monthly spend cap.
PRICES = {"claude-sonnet-5-5": (2.0, 10.0), "claude-opus-5-5": (4.0, 20.0), "claude-haiku-5-5": (0.10, 0.50)}
MONTHLY_CAP_USD = float(os.environ.get("CLASSIFIER_MONTHLY_CAP_USD", "15"))


def cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    pin, pout = PRICES.get(model, PRICES["claude-opus-5-5"])
    return (input_tokens * pin + output_tokens * pout) / 1_000_000
VERSION = "v2.1-2026-12-19"
MAX_DESC_CHARS = 9000

SYSTEM = """You classify job postings for aioperations.io, a dataset of US "AI operations" family jobs.
The dataset has two tracks. Decide the track first, then the rest.

TRACK 1 — OPERATIONS (in_scope=true, role_family = specialist | analyst | engineer | manager | lead | associate |
head | agent_operator | automation_specialist | other): roles whose main job is operating, running, supervising,
configuring, monitoring, improving, deploying or rolling out AI systems and AI agents inside a business function.
Typical titles: AI Operations Specialist / Analyst / Engineer / Manager / Lead / Associate, Head of AI Operations,
Agent Operator, Agent Operations, Agentic Operator, AI Deployment Manager/Lead, AI Enablement/Adoption Lead,
AI Implementation Analyst, AI Automation Specialist, "<Function> Operations & AI" roles (Support, Content,
Payroll, Marketing, Talent, Revenue operations where AI tools are the substance of the job), AI Transformation
Manager. The person runs AI; they do not primarily write the software.
  - role_family "engineer" is ONLY for titles that say operations/ops (e.g. "AI Operations Engineer",
    "AI Ops Engineer"). Any other engineer title is track 2 or out of scope.

TRACK 2 — ENGINEERING (in_scope=true, role_family = agentic_engineer): software or AI engineers whose job is to
build agents or agentic systems, internal or for customers: Agentic AI Engineer, AI Agent Engineer, Forward
Deployed Engineer (agentic / intelligent automation), Staff/Senior Software Engineer Agentic Applications or
Agentic Systems, Enterprise AI Agent Development Engineer, Agentic Platform infrastructure engineer, Solutions
Architect for agentic automation, Director of Engineering for agentic engineering, Head of Agentic Field
Engineering, Member of Technical Staff (agentic). ML-infrastructure roles titled "AI Operations" at AI product
companies (model serving, inference ops) also go here, not in track 1.

OUT OF SCOPE (in_scope=false):
- MLOps / ML platform / model training, research scientists, generic ML engineers with no agent-building focus.
- AIOps in the IT-monitoring sense (IT operations analytics, observability, NOC), including "AI Ops Engineer"
  at an IT-monitoring vendor when the posting is about monitoring products.
- Security engineers, product managers, product owners, designers, learning/content designers, data analysts
  and quant/trading developers even when the title says "agentic" or "AI".
- Generic operations roles at an AI company where the work is not operating AI (business ops, sales ops,
  people ops, finance ops) unless the posting says the job runs AI systems or builds AI workflows.
- Data-center, hardware, GPU-cluster operations. Data labeling / annotation gig work.
- Insurance, sales, real-estate, travel or call-center "agents" (the word agent means a person).
- Pre-sales or solutions roles whose job is selling, and internships whose work is not described.
When the posting shows a different employer than the board (a VC or accelerator board listing a portfolio
company's job), say so in scope_reason and put the hiring company's name in employer.

level: entry (0-2 yrs, associate, coordinator, junior, intern) | mid (2-5 yrs) | senior (5+ yrs, senior/staff/principal IC) |
       manager (people manager or "Manager" title) | director (director, head of, VP)
us_eligible: true if the job is located in the US or is remote and open to US-based candidates; false if it
requires being outside the US; null only if the posting gives no way to tell.
remote: onsite | hybrid | remote (null if not stated).
state: 2-letter US state code of the job location if one location is given, else null.
salary: only from the posting text. Copy numbers exactly; period is year or hour. If several US ranges are
given, use the widest overall min and max. null if none.
title_normalized: a clean canonical title without location, team names or req codes (e.g. "AI Operations Specialist").
tools: named software, platforms, models or frameworks the job asks for (e.g. n8n, Zapier, Make, OpenAI, Claude,
LangChain, Salesforce Agentforce, ServiceNow, Python, SQL). Max 15.
confidence: 0-1, your confidence in in_scope.
scope_reason: one short sentence.
employer: the hiring company's name when the posting shows it is a different company from the board's company
(e.g. a VC or accelerator board listing a portfolio company's job); otherwise null."""

SCHEMA = {
    "type": "object",
    "properties": {
        "in_scope": {"type": "boolean"},
        "scope_reason": {"type": "string"},
        "confidence": {"type": "number"},
        "title_normalized": {"type": "string"},
        "role_family": {"type": "string", "enum": ["specialist", "analyst", "engineer", "manager", "lead",
                                                   "associate", "head", "agent_operator", "automation_specialist",
                                                   "agentic_engineer", "other"]},
        "level": {"type": "string", "enum": ["entry", "mid", "senior", "manager", "director"]},
        "us_eligible": {"type": ["boolean", "null"]},
        "remote": {"anyOf": [{"type": "string", "enum": ["onsite", "hybrid", "remote"]}, {"type": "null"}]},
        "state": {"type": ["string", "null"]},
        "employment_type": {"anyOf": [{"type": "string", "enum": ["full_time", "part_time", "contract", "internship", "temporary"]}, {"type": "null"}]},
        "salary_min": {"type": ["number", "null"]},
        "salary_max": {"type": ["number", "null"]},
        "salary_period": {"anyOf": [{"type": "string", "enum": ["year", "hour"]}, {"type": "null"}]},
        "tools": {"type": "array", "items": {"type": "string"}},
        "employer": {"type": ["string", "null"]},
    },
    "required": ["in_scope", "scope_reason", "confidence", "title_normalized", "role_family", "level",
                 "us_eligible", "remote", "state", "employment_type", "salary_min", "salary_max",
                 "salary_period", "tools", "employer"],
    "additionalProperties": False,
}


class ClassifyError(Exception):
    pass


_client: anthropic.Anthropic | None = None


def client() -> anthropic.Anthropic:
    global _client
    if _client is None:
        _client = anthropic.Anthropic()
    return _client


def classify(company: str, title: str, location: str | None, description: str,
             feed_salary: str | None = None) -> dict:
    desc = (description or "")[:MAX_DESC_CHARS]
    user = (f"Company: {company}\nTitle: {title}\nLocation (from feed): {location or 'not given'}\n"
            f"Salary (from feed): {feed_salary or 'not given'}\n\nPosting:\n{desc}")
    try:
        resp = client().messages.create(
            model=MODEL,
            max_tokens=4000,
            system=[{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}],
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
            messages=[{"role": "user", "content": user}],
        )
    except anthropic.RateLimitError as e:
        raise ClassifyError(f"rate limited: {e}") from e
    except anthropic.APIStatusError as e:
        raise ClassifyError(f"API {e.status_code}: {e.message}") from e
    except anthropic.APIConnectionError as e:
        raise ClassifyError(f"connection: {e}") from e

    if resp.stop_reason == "refusal":
        raise ClassifyError("refused")
    if resp.stop_reason == "max_tokens":
        raise ClassifyError("hit max_tokens")
    text = next((b.text for b in resp.content if b.type == "text"), None)
    if not text:
        raise ClassifyError("no text block")
    try:
        out = json.loads(text)
    except json.JSONDecodeError as e:
        raise ClassifyError(f"bad JSON: {e}") from e
    out["_usage"] = {"input": resp.usage.input_tokens, "output": resp.usage.output_tokens,
                     "cache_read": getattr(resp.usage, "cache_read_input_tokens", 0) or 0}
    return out
