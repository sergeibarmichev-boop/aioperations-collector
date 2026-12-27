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
# States (and DC) whose law requires a pay range in the job posting itself, as in force in December 2026. The Dec 22 list came
# from two overviews written before the 2026 laws and missed three states. Added Dec 27, 2026 from law-firm notes on the laws
# themselves (Ogletree, Jackson Lewis): VA (Jul 1, 2026), ME (Jul 29, 2026), CT (Oct 1, 2026). Not here: NV, RI (not in the
# posting), DE (from Sep 2027). The same list is in the theme: AIO_PAY_LAW_STATES in inc/jobs.php.
PAY_TRANSPARENCY = {"CA", "CO", "CT", "DC", "HI", "IL", "MA", "MD", "ME", "MN", "NJ", "NY", "VA", "VT", "WA"}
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
    elif wp in ("onsite", "on-site", "on site", "in office", "in-office", "inoffice") or re.search(r"\boffice\b", low):
        remote = "onsite"
    # A city alone says nothing about the arrangement: it stays None, and work_arrangement() reads the posting text.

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
    city = clean_city(city)
    if len(re.findall(r"\bremote\b", low)) > 1:        # "Remote - DC; Remote - NJ; ...": no one home city or state
        city = state = None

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


# ---- a US label on a job that is somewhere else ---------------------------------------
# Places that are never a US town on their own. Dublin, London, Paris and the like are left out on purpose: "Dublin,
# United States" with the state missing is Ohio or California.
ABROAD = {
    "canada": "CA", "toronto": "CA", "montreal": "CA", "united kingdom": "GB", "ireland": "IE", "germany": "DE", "france": "FR",
    "india": "IN", "bangalore": "IN", "bengaluru": "IN", "hyderabad": "IN", "singapore": "SG", "australia": "AU", "japan": "JP",
    "tokyo": "JP", "south korea": "KR", "seoul": "KR", "netherlands": "NL", "spain": "ES", "portugal": "PT", "italy": "IT",
    "sweden": "SE", "switzerland": "CH", "denmark": "DK", "belgium": "BE", "poland": "PL", "brazil": "BR", "mexico": "MX",
    "israel": "IL", "tel aviv": "IL",
}
_ABROAD = "|".join(ABROAD)
_US_TAIL = re.compile(r"(?:\s*,\s*(?:us|usa|united states(?: of america)?)?)+\s*$", re.I)
_LOCATED = re.compile(rf"\bthis (?:role|position|job) is (?:located|based) in (?:[A-Z][\w.'\- ]{{1,30}},\s*)?({_ABROAD})\b"
                      r"(?!\s*(?:,|/|or\b|and\b))", re.I)


def abroad(location: str | None, text: str | None) -> str | None:
    """Country code when a posting the feed labels US is somewhere else, else None. Two cases, both found Dec 26, 2026:
    the place itself is another country and only the feed's country field says US ("Canada, US, United States"; "Toronto"),
    or the posting says outright that the role is located abroad (listed under Washington, D.C., "located in Tokyo, Japan")."""
    place = re.sub(r"^\s*all cities\s*,\s*", "", _US_TAIL.sub("", location or ""), flags=re.I).strip().lower()
    if place in ABROAD:
        return ABROAD[place]
    m = _LOCATED.search(text or "")
    return ABROAD[m.group(1).lower()] if m else None


# ---- city names and work arrangement ----------------------------------------------
CITY_FIX = {"sf": "San Francisco", "san francsisco": "San Francisco", "nyc": "New York", "new york city": "New York",
            "pari": "New York"}  # Omnea typed "Pari" as the city of its New York jobs


def clean_city(city: str | None) -> str | None:
    """Employer typos and prefixes: "Sf", "San Francsisco", "Hybrid - Dallas", "New York City" -> one name per city."""
    c = re.sub(r"^\s*(?:hybrid|remote|onsite|on-site)\s*[-–:]\s*", "", city or "", flags=re.I).strip()
    return CITY_FIX.get(c.lower(), c) or None


_NUM = r"(?:\d|one|two|three|four|five)"
_DAYS = rf"{_NUM}(?:\s*(?:-|–|to)\s*{_NUM})?\s*(?:\+\s*)?days?(?:\s+(?:a|per|each|every)\s+week)?"
# Statements about this job's arrangement, strongest first. Phrases about the company ("remote-first", "hybrid cloud",
# "remote interviews") are deliberately not here: a wrong label is worse than "not stated".
ARRANGEMENT = (
    ("onsite", re.compile(rf"remote (?:and/or|or|and) hybrid work will not|not eligible for (?:remote|hybrid)|#li-on-?site\b|"
                          rf"\b(?:five|5) days (?:a|per) week[ ,]*(?:in|at|from)[ -]|"
                          rf"(?:in[- ]office|in the office|from the [\w ]{{0,25}}office|on-?site) (?:five|5) days|"
                          rf"requires you to be on-?site|(?:role|position|roles) (?:is|are|will be) (?:fully |100% )?(?:on-?site|in[- ]person|in[- ]office)\b|"
                          rf"location:\s*on-?site|\(on-?site\)", re.I)),
    ("hybrid", re.compile(rf"#li-hybrid\b|\bhybrid[ -](?:role|position|work schedule|schedule|work model|working model|permitted|"
                          rf"opportunity|work arrangement|basis|work policies|job)\b|(?:role|position|job) (?:is|as) (?:a )?(?:designated as )?(?:a )?hybrid\b|"
                          rf"\(hybrid\)|[-–—,] ?hybrid\s*(?:\n|$)|"
                          rf"(?:at least|minimum of|expected)?\s*{_DAYS} (?:in|from|at) (?:the|our) [\w ]{{0,25}}office|"
                          rf"in[- ](?:the )?office (?:at least |a minimum of )?(?:one|two|three|four|[1-4])\s*(?:-\s*[2-4]\s*)?days|"
                          rf"in[- ]person attendance expected at least [1-4] days", re.I)),
    ("remote", re.compile(r"#li-remote\b|\b(?:100%|fully|completely) remote\b|\bremote[ -]eligible\b|"
                          r"\b(?:this|the) (?:is a |role is |position is |job is )(?:a )?(?:fully )?remote\b|\bthis is a (?:fully )?remote\b|"
                          r"\b(?:unless otherwise specified, )?this role is remote\b|(?:^|\n|:)\s*remote but must\b|"
                          r"(?<!not a )(?<!not a fully )\bremote (?:role|position|opportunity)\b", re.I)),
)


def work_arrangement(title: str | None, text: str | None) -> str | None:
    """remote / hybrid / onsite when the posting itself says so, else None ("not stated"). Used only when the
    employer's feed and location line are silent. Until Dec 22, 2026 silence was recorded as on-site."""
    t = (title or "") + "\n" + (text or "")
    for label, rx in ARRANGEMENT:
        if rx.search(t):
            return label
    return None


# ---- salary --------------------------------------------------------------------
_MONEY = r"\$\s?(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s?([kK])?"
SAL_RANGE = re.compile(_MONEY + r"(?:\s*USD)?\s*(?:-|–|—|to|and)\s*" + _MONEY +
                       r"(?:\s*USD)?(?:\s*(?:per|/|an?)\s*(hour|hr|year|yr|annum|annually))?", re.I)
_SPLIT_NUM = re.compile(r"(\$\s?\d{1,2}) (\d{1,2},\d{3})\b")      # "$17 0,000": a space left by the employer's markup
_OTE = re.compile(r"\bOTE\b|on[- ]target|\bTTC\b|total target", re.I)


def _num(v: str, k: str | None) -> float:
    n = float(v.replace(",", ""))
    return n * 1000 if k else n


def salary_ranges(text: str) -> list[dict]:
    """Every US dollar pay range in a posting, in order, each with the words between it and the range before it."""
    text = _SPLIT_NUM.sub(r"\1\2", text or "")
    out, prev_end = [], 0
    for m in SAL_RANGE.finditer(text):
        if re.search(r"[A-Z]$", text[max(0, m.start() - 1):m.start()]) or re.match(r"\s*(?:CAD|AUD|SGD)\b", text[m.end():m.end() + 5]):
            continue                       # CA$, S$: not US dollars
        if re.search(r"\sand\s", m.group(0)) and not re.search(r"between[^$]{0,20}$", text[:m.start()], re.I):
            continue                       # "$5,000 and $10,000" is a range only after "between"
        lo, hi = _num(m.group(1), m.group(2)), _num(m.group(3), m.group(4))
        if hi < lo:
            continue
        tail = text[m.end():m.end() + 12].lower()
        if re.match(r"\s*(m\b|mm\b|b\b|million|billion)", tail):
            continue                       # funding or revenue, not pay
        per = (m.group(5) or "").lower()
        period = "hour" if per in ("hour", "hr") or hi < 300 else "year"
        if period == "hour" and lo < 7.25:
            continue                       # below federal minimum wage: not a pay range
        if period == "year" and lo < 15000:
            continue                       # e.g. "$5 - $10 million" funding sentences
        out.append({"salary_min": lo, "salary_max": hi, "salary_currency": "USD", "salary_period": period,
                    "label": text[max(prev_end, m.start() - 220):m.start()]})
        prev_end = m.end()
    return out


def parse_salary(text: str, city: str | None = None, state: str | None = None) -> dict | None:
    """The posting's own US range. When it lists ranges by place, the one for this job's city, then its state;
    otherwise the first. Base pay wins over an on-target-earnings range when both are given."""
    found = salary_ranges(text)
    # the first range is kept even under an OTE heading: then on-target pay is all the posting gives
    found = found[:1] + [r for r in found[1:] if not _OTE.search(r["label"][-90:])]
    if not found:
        return None
    pick = found[0]
    if len(found) > 1:
        rx = [rf"\b{re.escape(city)}\b"] if city else []
        if state:
            rx += [rf"\b{state}\b", rf"\b{re.escape(STATES.get(state, state))}\b(?! \()"]
        for r in rx:
            hit = next((f for f in found if re.search(r, f["label"])), None)
            if hit:
                pick = hit
                break
        else:
            if all(re.search(r"\blevel\s*(?:\d|I+\b)", f["label"], re.I) for f in found):
                # one posting for several levels ("Level 1: ... Level 2: ..."): the whole span
                pick = {**pick, "salary_min": min(f["salary_min"] for f in found), "salary_max": max(f["salary_max"] for f in found)}
    return {k: v for k, v in pick.items() if k != "label"}


# ---- tools ---------------------------------------------------------------------
TOOLS = {
    "n8n": r"\bn8n\b", "Make": r"\bmake\.com\b|\bmake \(formerly integromat\)|\bintegromat\b",
    "Zapier": r"\bzapier\b", "OpenAI": r"\bopenai\b|\bchatgpt\b|\bgpt-?\d", "Claude": r"\bclaude\b|\banthropic\b",
    "Gemini": r"\bgemini\b", "LangChain": r"\blangchain\b", "LangGraph": r"\blanggraph\b", "LlamaIndex": r"\bllamaindex\b",
    "CrewAI": r"\bcrewai\b", "AutoGen": r"\bautogen\b", "Salesforce Agentforce": r"\bagentforce\b",
    "Microsoft Copilot Studio": r"\bcopilot studio\b", "Microsoft Copilot": r"\bmicrosoft 365 copilot\b|\bm365 copilot\b",
    "ServiceNow": r"\bservicenow\b", "UiPath": r"\buipath\b", "Power Automate": r"\bpower automate\b",
    "Workato": r"\bworkato\b", "Retool": r"\bretool\b", "Airtable": r"\bairtable\b", "Python": r"\bpython\b",
    "SQL": r"\bsql\b", "Salesforce": r"\bsalesforce\b(?! ventures)", "HubSpot": r"\bhubspot\b", "Zendesk": r"\bzendesk\b",
    "Intercom": r"\bintercom\b", "Sierra": r"\bsierra\.ai\b", "Decagon": r"\bdecagon\b", "Glean": r"\bglean\b",
    "Vertex AI": r"\bvertex ai\b", "AWS Bedrock": r"\bbedrock\b", "Azure OpenAI": r"\bazure openai\b",
    "RAG": r"\brag\b|retrieval[- ]augmented", "Prompt engineering": r"\bprompt engineering\b",
    "Evals": r"\bevals?\b|\bevaluation framework", "MCP": r"\bmodel context protocol\b|\bmcp\b",
}
_TOOLS = {k: re.compile(v, re.I) for k, v in TOOLS.items()}


# One tool, one name: short and long forms or spellings of the same product, as the classifier writes them
# (lower case -> the name we count). Only exact synonyms: a product that was renamed or a different edition
# ("ChatGPT Enterprise") stays apart. Jobs keep the names they were stored with; this is applied when they are read.
TOOL_NAMES = {
    "model context protocol": "MCP", "adk": "Google ADK", "google agent development kit": "Google ADK",
    "amazon bedrock": "AWS Bedrock", "bedrock": "AWS Bedrock", "bedrock agentcore": "AWS Bedrock AgentCore",
    "amazon bedrock agentcore": "AWS Bedrock AgentCore", "anthropic claude": "Claude", "google gemini": "Gemini",
    "gcp": "Google Cloud", "google cloud platform": "Google Cloud", "microsoft azure": "Azure", "cdk": "AWS CDK",
    "step functions": "AWS Step Functions", "teams": "Microsoft Teams", "power platform": "Microsoft Power Platform",
    "powerbi": "Power BI", "microsoft power bi": "Power BI", "postgres": "PostgreSQL", "custom gpts": "Custom GPTs",
    "copilot studio": "Microsoft Copilot Studio", "agentforce": "Salesforce Agentforce",
    "microsoft power automate": "Power Automate", "amazon web services": "AWS",
}


def tool_names(tools) -> list[str]:
    """A job's tools under the names we count, each once."""
    return sorted({TOOL_NAMES.get(t.strip().lower(), t.strip()) for t in tools or [] if t and t.strip()})


def find_tools(text: str) -> list[str]:
    return sorted(k for k, rx in _TOOLS.items() if rx.search(text or ""))
