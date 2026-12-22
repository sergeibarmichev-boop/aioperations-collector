"""AI Operations Hiring Index: freeze one month's numbers into data/index/{YYYY-MM}.json.

Reads the open-jobs export (data/export/open_jobs.json, written by collector/export_jobs.py) and
computes the index tables with the same rules the live site uses (inc/jobs.php):
  - salary = midpoint of the employer-posted annual range; hourly, non-USD and missing ranges left out
  - percentiles by linear interpolation; medians shown from n>=3
Each issue is written once and kept forever (the site serves /index/{YYYY-MM}/ from this file), so later
issues can show month-over-month change against it.

Operations track only (scope decision Dec 19, 2026): engineering-track jobs (role_family agentic_engineer)
are left out. Open roles count multi-location copies of one requisition once (collector/scope.role_key).

Usage: python -m collector.index_snapshot --issue 0 --month 2026-12 [--src data/export/open_jobs.json]
       [--restated "re-stated Dec 19 after scope review"] [--force]   (--force only for a one-time re-statement)
"""
import argparse
import collections
import json
import os
import re

from .scope import ENGINEERING_FAMILIES, ENTERPRISE_ATS, role_key

ROLE_LABELS = {
    'specialist': 'AI Operations Specialist', 'analyst': 'AI Operations Analyst',
    'engineer': 'AI Operations Engineer', 'manager': 'AI Operations Manager', 'lead': 'AI Operations Lead',
    'associate': 'AI Operations Associate', 'head': 'Head of AI Operations / Director',
    'agent_operator': 'Agent Operator', 'automation_specialist': 'AI Automation Specialist', 'other': 'Other',
}
LEVEL_ORDER = ['entry', 'mid', 'senior', 'manager', 'director']
LEVEL_LABELS = {'entry': 'Entry', 'mid': 'Mid', 'senior': 'Senior', 'manager': 'Manager', 'director': 'Director'}
REMOTE_LABELS = {'remote': 'Remote', 'hybrid': 'Hybrid', 'onsite': 'On-site'}
BANDS = [(0, 100_000, 'Under $100K'), (100_000, 150_000, '$100K–$150K'), (150_000, 200_000, '$150K–$200K'),
         (200_000, 250_000, '$200K–$250K'), (250_000, 10**9, '$250K and up')]
# Words employers put in the job title. One title can match several.
TITLE_WORDS = [
    ('"AI Operations" or "AI Ops"', r'\bAI\s*Op(eration)?s\b'),
    ('Agent or agentic', r'\bagent(ic|s)?\b'),
    ('Automation', r'automation'),
    ('Deployment / forward deployed', r'deploy'),
    ('Enablement', r'enablement'),
]
PAY_TRANSPARENCY = {'CA', 'CO', 'NY', 'WA', 'IL', 'MD', 'MN', 'HI', 'DC', 'NJ', 'VT', 'MA'}


def mid(j):
    if j.get('salary_period') != 'year' or (j.get('salary_currency') or 'USD') != 'USD':
        return None
    a, b = j.get('salary_min'), j.get('salary_max')
    if a is None and b is None:
        return None
    a, b = a or b, b or a
    return (a + b) / 2


def pct(vals, p):
    v = sorted(vals)
    if not v:
        return None
    i = (len(v) - 1) * p / 100
    lo, hi = int(i), min(int(i) + 1, len(v) - 1)
    return v[lo] + (v[hi] - v[lo]) * (i - lo)


def pay(vals):
    n = len(vals)
    return {'n': n, 'median': round(pct(vals, 50)) if n >= 3 else None,
            'p25': round(pct(vals, 25)) if n >= 4 else None, 'p75': round(pct(vals, 75)) if n >= 4 else None}


def clean_company(name):
    return re.sub(r'\s*\((Ashby|Lever|Greenhouse)\)\s*$', '', name or '').strip()


def build(src, issue, month, restated=None):
    feed = json.load(open(src))
    jobs = [j for j in feed['jobs'] if j.get('role_family') not in ENGINEERING_FAMILIES]
    for j in jobs:
        if j.get('employer_name'):
            j['company_name'] = j['employer_name']
    n = len(jobs)
    mids = [m for m in map(mid, jobs) if m is not None]
    share = lambda k: round(100 * k / n) if n else 0

    def group(key, labels=None, order=None):
        counts = collections.Counter(j.get(key) or 'other' for j in jobs)
        keys = order or [k for k, _ in counts.most_common()]
        out = []
        for k in keys:
            if not counts.get(k):
                continue
            ms = [m for j in jobs if (j.get(key) or 'other') == k for m in [mid(j)] if m is not None]
            out.append({'key': k, 'label': (labels or {}).get(k, k), 'jobs': counts[k], 'share': share(counts[k]), 'pay': pay(ms)})
        return out

    tools = collections.Counter(t for j in jobs for t in set(j.get('tools') or []))
    states = collections.Counter(j['state'] for j in jobs if j.get('state'))
    companies = collections.Counter(clean_company(j['company_name']) for j in jobs)
    bands = [{'label': lab, 'jobs': sum(1 for m in mids if lo <= m < hi)} for lo, hi, lab in BANDS]
    pt = [j for j in jobs if j.get('state') in PAY_TRANSPARENCY]

    return {
        'issue': issue,
        'month': month,
        'title': 'AI Operations Hiring Index #%d' % issue,
        'data_date': feed['exported_at'][:10],
        'exported_at': feed['exported_at'],
        'headline': {
            'open_jobs': n,
            'open_roles': len({role_key(clean_company(j['company_name']), j.get('title_normalized'), j['title']) for j in jobs}),
            'companies_hiring': len(companies),
            'companies_tracked': feed.get('companies_tracked'),
            'median_pay': round(pct(mids, 50)) if mids else None,
            'p25_pay': round(pct(mids, 25)) if mids else None,
            'p75_pay': round(pct(mids, 75)) if mids else None,
            'with_salary': len(mids),
            'salary_share': share(len(mids)),
            'remote_share': share(sum(1 for j in jobs if j.get('remote') == 'remote')),
            'title_says_ai_ops_share': share(sum(1 for j in jobs if re.search(TITLE_WORDS[0][1], j['title'], re.I))),
        },
        'roles': group('role_family', ROLE_LABELS),
        'levels': group('level', LEVEL_LABELS, LEVEL_ORDER),
        'remote': group('remote', REMOTE_LABELS, ['remote', 'hybrid', 'onsite']),
        'salary_bands': bands,
        'tools': [{'label': t, 'jobs': c, 'share': share(c)} for t, c in tools.most_common(15)],
        'states': [{'label': s, 'jobs': c, 'share': share(c)} for s, c in states.most_common(10)],
        'no_state': sum(1 for j in jobs if not j.get('state')),
        'title_words': [{'label': lab, 'jobs': k, 'share': share(k)} for lab, p in TITLE_WORDS
                        for k in [sum(1 for j in jobs if re.search(p, j['title'], re.I))]],
        'top_companies': [{'label': c, 'jobs': k} for c, k in companies.most_common(10)],
        'pay_transparency': {'jobs': len(pt), 'with_salary': sum(1 for j in pt if mid(j) is not None),
                             'other_jobs': n - len(pt),
                             'other_with_salary': sum(1 for j in jobs if j.get('state') not in PAY_TRANSPARENCY and mid(j) is not None)},
        'enterprise_ats_share': (share(sum(1 for j in jobs if j.get('ats_type') in ENTERPRISE_ATS))
                                 if any('ats_type' in j for j in jobs) else None),
        'restated': restated,
        'excluded_from_pay': {'hourly': sum(1 for j in jobs if j.get('salary_period') == 'hour'),
                              'non_usd': sum(1 for j in jobs if j.get('salary_currency') not in (None, 'USD'))},
    }


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--issue', type=int, required=True)
    ap.add_argument('--month', required=True)
    ap.add_argument('--src', default='data/export/open_jobs.json')
    ap.add_argument('--out', default='data/index')
    ap.add_argument('--restated', default=None, help='one-line note shown on the issue page')
    ap.add_argument('--force', action='store_true', help='overwrite a published issue (one-time re-statement only)')
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    path = os.path.join(a.out, a.month + '.json')
    if os.path.exists(path) and not a.force:
        raise SystemExit(path + ' exists: an issue is frozen once published. Delete it by hand only if it was never published.')
    snap = build(a.src, a.issue, a.month, a.restated)
    json.dump(snap, open(path, 'w'), indent=1, ensure_ascii=False)
    print(path, json.dumps(snap['headline']))
