"""Vocabulary index (Dec 20 2026 work order, C11): which words the profession's postings use, day by day.

For a fixed word list, the number of open operations-track jobs whose title or posting text uses the term
(one count per job, however often it repeats). Stored by history.py as daily_stats rows
metric 'vocab' (dim = term), n = open jobs that day, so the series is frozen nightly like every other number;
the monthly index is the average of the month's days. The list is fixed: a term is added with a start date,
never removed, so the series stay comparable.

Agent platforms (C12, platform share) use the same mechanism with metric 'platform'.
"""
from __future__ import annotations

import re

# term -> pattern (case-insensitive unless the pattern sets (?-i)). Added Dec 20 2026.
TERMS = {
    "agent": r"\bagents?\b",
    "agentic": r"\bagentic\b",
    "copilot": r"\bco-?pilots?\b",
    "prompt": r"\bprompt(s|ing| engineering)?\b",
    "workflow": r"\bwork-?flows?\b",
    "evals": r"\bevals?\b|\bevaluations? (framework|harness|suite)s?\b|\bmodel evaluation\b",
    "guardrails": r"\bguard-?rails?\b",
    "human-in-the-loop": r"\bhuman[- ]in[- ](the[- ])?loop\b|\bHITL\b",
    "n8n": r"\bn8n\b",
    "make.com": r"\bmake\.com\b|\bintegromat\b|(?-i:\bMake\b)(?=[ ,/(]{1,3}(?:formerly|Zapier|n8n))|(?<=Zapier, )(?-i:Make)\b|(?<=n8n, )(?-i:Make)\b",
    "zapier": r"\bzapier\b",
    "agentforce": r"\bagentforce\b",
    "copilot studio": r"\bcopilot studio\b",
    "mcp": r"\bMCP\b|\bmodel context protocol\b",
    "rag": r"\bRAG\b|\bretrieval[- ]augmented\b",
    "llm": r"\bLLMs?\b|\blarge language models?\b",
}

# Agent platforms named in postings (C12): a market-share proxy among employers.
PLATFORMS = {
    "Salesforce Agentforce": r"\bagentforce\b",
    "Microsoft Copilot Studio": r"\bcopilot studio\b",
    "Microsoft 365 Copilot": r"\b(microsoft|m365|ms) ?(365 )?copilot\b",
    "Google Vertex AI": r"\bvertex( ai)?\b|\bagentspace\b|\bgemini enterprise\b",
    "Amazon Bedrock": r"\bbedrock\b|\bamazon q\b",
    "ServiceNow": r"\bservicenow\b|\bnow assist\b",
    "UiPath": r"\buipath\b",
    "OpenAI": r"\bopenai\b|\bchatgpt\b",
    "Anthropic Claude": r"\banthropic\b|\bclaude\b",
    "LangChain / LangGraph": r"\blang(chain|graph|smith)\b",
    "n8n": r"\bn8n\b",
    "Zapier": r"\bzapier\b",
}

_TERMS = {k: re.compile(v, re.I) for k, v in TERMS.items()}
_PLATFORMS = {k: re.compile(v, re.I) for k, v in PLATFORMS.items()}


def text_of(j: dict) -> str:
    return f"{j.get('title') or ''}\n{j.get('description_raw') or ''}"


def day_rows(jobs: list[dict]) -> list[tuple[str, str, float, int]]:
    n = len(jobs)
    texts = [text_of(j) for j in jobs]
    rows = [("vocab", term, sum(1 for t in texts if rx.search(t)), n) for term, rx in _TERMS.items()]
    rows += [("platform", name, sum(1 for t in texts if rx.search(t)), n) for name, rx in _PLATFORMS.items()]
    return rows
