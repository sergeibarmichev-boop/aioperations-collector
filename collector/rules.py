"""Deterministic rules: title pre-filter, US/remote detection, salary parsing, tools.

The pre-filter is deliberately broad (recall first). Claude decides in_scope.
"""
from __future__ import annotations

import re

# ---- title pre-filter -------------------------------------------------------
# name -> regex. First match wins and is stored in jobs.prefilter_hit.
PREFILTER = [
    ("ai_operations",  r"\bai[\s\-/]*(ops|operations?)\b"),
    # "operations ... AI": the AI must be named as AI; a bare "agent" is an insurance, sales or call-center agent.
    ("ops_of_ai",      r"\boperations?\b.*\b(ai|artificial intelligence|genai|llm|ai agents?|agentic)\b"),
    ("ai_then_ops",    r"\b(ai|artificial intelligence|genai|llm)\b.*\boperations?\b"),
    ("agent_operator", r"\b(ai\s+)?agent\s+(operator|supervisor|ops|operations|trainer|reliability)\b"),
    ("ai_agent_role",  r"\bai\s+agent\b.*\b(specialist|analyst|manager|lead|associate|operator|engineer)\b"),
    # Operator-side agentic roles (the headline track).
    ("agentic_ops",    r"\bagentic\b.*\b(operator|operations?|ops|deployment|adoption|enablement|transformation|"
                       r"workflow|automation|solutions?|specialist|analyst|manager|lead|associate)\b|"
                       r"\b(operator|operations?|ops|deployment|adoption|enablement|transformation)\b.*\bagentic\b"),
    # Engineers who build agents (the engineering track, kept in its own tab).
    ("agentic_eng",    r"\bagentic\b.*\b(engineer|engineering|developer|architect|technical staff)\b|"
                       r"\b(engineer|developer|architect)\b.*\bagentic\b"),
    ("ai_automation",  r"\b(ai|intelligent)\s+automation\b"),
    ("ai_enablement",  r"\bai\s+(enablement|adoption|implementation|deployment)\s+(specialist|manager|lead|analyst|associate)\b"),
]
_PREFILTER = [(n, re.compile(p, re.I)) for n, p in PREFILTER]

# Hard excludes before paying for classification (scope decisions Dec 19, 2026: original list, plus the
# title patterns that the first day's manual review found out of scope).
EXCLUDE = re.compile(
    r"\b(mlops|ml\s*ops|aiops\b(?!.*\bagent)|machine learning engineer|research scientist|"
    r"data center|datacenter technician|chip|silicon|"
    r"security engineer|product manager|product owner|learning experience|instructional designer|"
    r"(insurance|sales|real estate|call cent(er|re)|customer service|travel|licensed|former)\s+agents?|"
    r"quantitative|trading systems)\b", re.I)


def prefilter(title: str) -> str | None:
    if not title or EXCLUDE.search(title):
        return None
    for name, rx in _PREFILTER:
        if rx.search(title):
            return name
    return None


# ---- location ----------------------------------------------------------------
STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California", "CO": "Colorado",
    "CT": "Connecticut", "DE": "Delaware", "DC": "District of Columbia", "FL": "Florida", "GA": "Georgia",
    "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas",
    "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts", "MI": "Michigan",
    "MN": "Minnesota", "MS": "Mississippi", "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
    "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York", "NC": "North Carolina",
    "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island",
    "SC": "South Carolina", "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont",
    "VA": "Virginia", "WA": "Washington", "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming",
}
NAME_TO_CODE = {v.lower(): k for k, v in STATES.items()}
CITY_TO_STATE = {
    "san francisco": "CA", "sf": "CA", "los angeles": "CA", "san jose": "CA", "palo alto": "CA", "mountain view": "CA",
    "menlo park": "CA", "sunnyvale": "CA", "san diego": "CA", "oakland": "CA", "santa clara": "CA", "irvine": "CA",
    "new york": "NY", "nyc": "NY", "brooklyn": "NY", "seattle": "WA", "bellevue": "WA", "redmond": "WA",
    "austin": "TX", "dallas": "TX", "houston": "TX", "boston": "MA", "cambridge": "MA", "chicago": "IL",
    "denver": "CO", "boulder": "CO", "atlanta": "GA", "miami": "FL", "tampa": "FL", "washington, dc": "DC",
    "philadelphia": "PA", "pittsburgh": "PA", "salt lake city": "UT", "phoenix": "AZ", "portland": "OR",
    "nashville": "TN", "raleigh": "NC", "charlotte": "NC", "minneapolis": "MN", "detroit": "MI",
}
PAY_TRANSPARENCY = {"CA", "CO", "NY", "WA", "IL"}
NON_US = re.compile(r"\b(canada|toronto|vancouver|montreal|uk|united kingdom|london|ireland|dublin|germany|berlin|"
                    r"france|paris|india|bangalore|bengaluru|hyderabad|singapore|australia|sydney|japan|tokyo|"
                    r"netherlands|amsterdam|utrecht|rotterdam|spain|madrid|barcelona|portugal|lisbon|italy|milan|sweden|stockholm|switzerland|zurich|denmark|copenhagen|belgium|brussels|poland|brazil|mexico|israel|tel aviv|emea|apac|latam|europe)\b", re.I)
US_HINT = re.compile(r"\b(united states|usa|u\.s\.|us-remote|remote[\s\-,(]*us\b|us[\s\-,)]*remote|americas|north america)\b", re.I)


US_COUNTRY = {"US", "USA", "U.S.", "U.S.A.", "UNITED STATES", "UNITED STATES OF AMERICA", "AMERICA"}


WASHINGTON_DC = re.compile(r"\bwashington,?\s*d\.?\s?c\b", re.I)


def parse_location(loc: str | None, country: str | None = None, region: str | None = None,
                   workplace: str | None = None) -> dict:
    """Return remote, city, state, country, us_eligible (None = unknown, Claude decides)."""
    text = (loc or "").strip()
    low = text.lower()
    remote = None
    wp = (workplace or "").lower()
    if "remote" in wp or "remote" in low:
        remote = "remote"
    elif "hybrid" in wp or "hybrid" in low:
        remote = "hybrid"
    elif wp in ("onsite", "on-site", "in office", "inoffice") or (text and "remote" not in low):
        remote = "onsite"

    state = city = None
    ctry = (country or "").strip().upper()
    if ctry in US_COUNTRY:
        ctry = "US"
    if ctry and ctry != "US":
        # A known non-US country wins: feeds give foreign region codes that look like states
        # (Utrecht NL-UT -> "UT", Comunidad de Madrid ES-MD -> "MD"). Dec 20: jobs 583, 625.
        return {"remote": remote, "city": None, "state": None, "country": ctry, "us_eligible": False,
                "pay_transparency_state": None}
    if region:
        state = region.upper() if region.upper() in STATES else NAME_TO_CODE.get(region.lower())
    if not state:
        m = re.search(r",\s*([A-Z]{2})\b", text)
        if m and m.group(1) in STATES:
            state = m.group(1)
    if not state and WASHINGTON_DC.search(text):      # "Washington, D.C." is not the state of Washington
        state = "DC"
    if not state:
        for name, code in NAME_TO_CODE.items():
            if re.search(rf"\b{re.escape(name)}\b", low):
                state = code
                break
    if not state:
        for c, code in CITY_TO_STATE.items():
            if re.search(rf"\b{re.escape(c)}\b", low):
                state, city = code, c.title()
                break
    if state and not city:
        m = re.match(r"\s*([A-Za-z .'\-]+?),\s*", text)
        if m and m.group(1).lower() not in ("remote", "hybrid", "united states", "us", "usa"):
            city = m.group(1).strip()

    if NON_US.search(text) and not US_HINT.search(text) and not re.search(r",\s*[A-Z]{2}\s*$", text):
        # "Utrecht, UT, Netherlands" / "Madrid, MD, Spain": a foreign country name beats a state-like code
        state, city = None, None
    if ctry == "US" or state or US_HINT.search(text):
        us = True
        ctry = "US"
    elif NON_US.search(text):
        us = False
    else:
        us = None
    return {"remote": remote, "city": city, "state": state, "country": ctry or None, "us_eligible": us,
            "pay_transparency_state": (state in PAY_TRANSPARENCY) if state else None}


# ---- salary --------------------------------------------------------------------
_MONEY = r"\$\s?(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)\s?([kK])?"
SAL_RANGE = re.compile(_MONEY + r"\s*(?:-|–|—|to)\s*" + _MONEY + r"(?:\s*(?:USD|usd))?(?:\s*(?:per|/|an?)\s*(hour|hr|year|yr|annum|annually))?")


def _num(v: str, k: str | None) -> float:
    n = float(v.replace(",", ""))
    return n * 1000 if k else n


def parse_salary(text: str) -> dict | None:
    if not text:
        return None
    for m in SAL_RANGE.finditer(text):
        lo, hi = _num(m.group(1), m.group(2)), _num(m.group(3), m.group(4))
        if hi < lo:
            continue
        tail = text[m.end():m.end() + 12].lower()
        if re.match(r"\s*(m\b|mm\b|b\b|million|billion)", tail):
            continue                       # funding or revenue, not pay
        per = (m.group(5) or "").lower()
        if per in ("hour", "hr") or hi < 300:
            period = "hour"
        else:
            period = "year"
        if period == "hour" and lo < 7.25:
            continue                       # below federal minimum wage: not a pay range
        if period == "year" and lo < 15000:
            continue                       # e.g. "$5 - $10 million" funding sentences
        return {"salary_min": lo, "salary_max": hi, "salary_currency": "USD", "salary_period": period}
    return None


# ---- tools ---------------------------------------------------------------------
TOOLS = {
    "n8n": r"\bn8n\b", "Make": r"\bmake\.com\b|\bmake \(formerly integromat\)|\bintegromat\b",
    "Zapier": r"\bzapier\b", "OpenAI": r"\bopenai\b|\bchatgpt\b|\bgpt-?\d", "Claude": r"\bclaude\b|\banthropic\b",
    "Gemini": r"\bgemini\b", "LangChain": r"\blangchain\b", "LangGraph": r"\blanggraph\b", "LlamaIndex": r"\bllamaindex\b",
    "CrewAI": r"\bcrewai\b", "AutoGen": r"\bautogen\b", "Salesforce Agentforce": r"\bagentforce\b",
    "Microsoft Copilot Studio": r"\bcopilot studio\b", "Microsoft Copilot": r"\bmicrosoft 365 copilot\b|\bm365 copilot\b",
    "ServiceNow": r"\bservicenow\b", "UiPath": r"\buipath\b", "Power Automate": r"\bpower automate\b",
    "Workato": r"\bworkato\b", "Retool": r"\bretool\b", "Airtable": r"\bairtable\b", "Python": r"\bpython\b",
    "SQL": r"\bsql\b", "Salesforce": r"\bsalesforce\b", "HubSpot": r"\bhubspot\b", "Zendesk": r"\bzendesk\b",
    "Intercom": r"\bintercom\b", "Sierra": r"\bsierra\.ai\b", "Decagon": r"\bdecagon\b", "Glean": r"\bglean\b",
    "Vertex AI": r"\bvertex ai\b", "AWS Bedrock": r"\bbedrock\b", "Azure OpenAI": r"\bazure openai\b",
    "RAG": r"\brag\b|retrieval[- ]augmented", "Prompt engineering": r"\bprompt engineering\b",
    "Evals": r"\bevals?\b|\bevaluation framework", "MCP": r"\bmodel context protocol\b|\bmcp\b",
}
_TOOLS = {k: re.compile(v, re.I) for k, v in TOOLS.items()}


def find_tools(text: str) -> list[str]:
    return sorted(k for k, rx in _TOOLS.items() if rx.search(text or ""))
