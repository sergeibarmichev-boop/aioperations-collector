"""Fetch and normalize public ATS job feeds (Greenhouse, Lever, Ashby).

All three are official, keyless, public JSON endpoints that the ATS vendors
publish for companies' own career pages. No HTML scraping.
"""
from __future__ import annotations

import contextlib
import html
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

import requests

UA = "aioperations-dataset/1.0 (+https://aioperations.io/methodology)"
TIMEOUT = 30


class FeedError(Exception):
    pass


class NotModified(Exception):
    """The board answered 304: nothing changed since the ETag we sent (single-request feeds only)."""


@dataclass
class Posting:
    ats_job_id: str
    title: str
    source_url: str | None
    location_raw: str | None
    description: str
    posted_at: datetime | None
    employment_type: str | None = None
    workplace: str | None = None          # remote/hybrid/onsite when the feed says
    country: str | None = None
    region: str | None = None             # state/province when the feed says
    city: str | None = None
    salary_min: float | None = None
    salary_max: float | None = None
    salary_currency: str | None = None
    salary_period: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)
    full: Any = None                      # the feed's whole record for this posting (raw archive), not stored in Postgres
    nearby_only: bool = False             # found by a search made only for the nearby titles: not for the main dataset


_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"[ \t\r\f\v]+")


def html_to_text(s: str | None) -> str:
    if not s:
        return ""
    s = html.unescape(s)                  # Greenhouse double-escapes content
    s = re.sub(r"(?i)<br\s*/?>|</p>|</li>|</h\d>", "\n", s)
    s = _TAG.sub(" ", s)
    s = html.unescape(s)
    s = _WS.sub(" ", s)
    return re.sub(r"\n\s*\n+", "\n\n", s).strip()


def _ts(value) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):   # Lever: epoch ms
        return datetime.fromtimestamp(value / 1000, tz=timezone.utc)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


RETRY_WAITS = (2, 6, 15, 30)   # seconds; ATS APIs rate-limit bursts with 429


# Hosts that rate-limit hard (Dec 20 nightly: 774 Workday + 485 Workable boards failed on HTTP 429
# at 12 workers). Requests to them go through a small per-host lane instead of the full pool.
HOST_LANES = {"myworkdayjobs.com": threading.Semaphore(3), "workable.com": threading.Semaphore(2)}


def _lane(url: str):
    host = urlparse(url).hostname or ""
    for suffix, sem in HOST_LANES.items():
        if host == suffix or host.endswith("." + suffix):
            return sem
    return contextlib.nullcontext()


def _retry_after(r) -> float:
    try:
        return min(float(r.headers.get("Retry-After", 0)), 60.0)
    except (TypeError, ValueError):
        return 0.0


# Per-thread: the ETag to send with the next board request, and the one the server returned.
_tl = threading.local()
# Request counters for the run log: host group -> [requests, HTTP 429s].
STATS: dict[str, list[int]] = {}
_stats_lock = threading.Lock()


def _count(url: str, status: int | None):
    host = urlparse(url).hostname or ""
    key = next((s for s in ("myworkdayjobs.com", "workable.com", "recruitee.com", "greenhouse.io", "lever.co",
                            "ashbyhq.com", "smartrecruiters.com") if host == s or host.endswith("." + s)), host)
    with _stats_lock:
        row = STATS.setdefault(key, [0, 0])
        row[0] += 1
        row[1] += status == 429


def _get(url: str, session: requests.Session, json_body: Any = None, etag: str | None = None) -> Any:
    """GET (or POST when json_body is given) with backoff on rate limits; returns parsed JSON.
    With etag, sends If-None-Match and raises NotModified on 304; the response ETag is left in _tl.etag."""
    r = None
    wait_next = 0.0
    for attempt, wait in enumerate((0,) + RETRY_WAITS):
        if wait:
            time.sleep(max(wait, wait_next))
        try:
            hdr = {"User-Agent": UA, "Accept": "application/json"}
            if etag:
                hdr["If-None-Match"] = etag
            with _lane(url):
                if json_body is None:
                    r = session.get(url, headers=hdr, timeout=TIMEOUT)
                else:
                    r = session.post(url, headers=hdr, json=json_body, timeout=TIMEOUT)
        except (requests.ConnectionError, requests.Timeout) as e:
            _count(url, None)
            if attempt == len(RETRY_WAITS):
                raise FeedError(f"network: {e.__class__.__name__}") from e
            continue
        _count(url, r.status_code)
        if r.status_code not in (429, 500, 502, 503, 504):
            break
        wait_next = _retry_after(r)
    if r is None:
        raise FeedError("network: no response")
    if r.status_code == 304 and etag:
        raise NotModified()
    _tl.etag = r.headers.get("ETag")
    if r.status_code == 404:
        raise FeedError("404 board not found")
    if r.status_code >= 400:
        raise FeedError(f"HTTP {r.status_code}")
    try:
        return r.json()
    except ValueError as e:
        raise FeedError(f"bad JSON: {e}") from e


def fetch_greenhouse(slug: str, session: requests.Session, etag: str | None = None) -> list[Posting]:
    data = _get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true", session, etag=etag)
    out = []
    for j in data.get("jobs", []):
        loc = (j.get("location") or {}).get("name")
        out.append(Posting(
            ats_job_id=str(j["id"]),
            title=(j.get("title") or "").strip(),
            source_url=j.get("absolute_url"),
            location_raw=loc,
            description=html_to_text(j.get("content")),
            posted_at=_ts(j.get("first_published") or j.get("updated_at")),
            raw={k: j.get(k) for k in ("id", "title", "absolute_url", "location", "updated_at",
                                       "first_published", "metadata", "departments", "offices")},
            full=j,
        ))
    return out


def fetch_lever(slug: str, session: requests.Session, etag: str | None = None) -> list[Posting]:
    data = _get(f"https://api.lever.co/v0/postings/{slug}?mode=json", session, etag=etag)
    if isinstance(data, dict) and data.get("ok") is False:
        raise FeedError(data.get("error", "lever error"))
    out = []
    for j in data:
        cat = j.get("categories") or {}
        sal = j.get("salaryRange") or {}
        desc = j.get("descriptionPlain") or html_to_text(j.get("description"))
        for lst in j.get("lists") or []:
            desc += "\n\n" + (lst.get("text") or "") + "\n" + html_to_text(lst.get("content"))
        if j.get("additionalPlain"):
            desc += "\n\n" + j["additionalPlain"]
        out.append(Posting(
            ats_job_id=str(j["id"]),
            title=(j.get("text") or "").strip(),
            source_url=j.get("hostedUrl"),
            location_raw=cat.get("location") or ", ".join(cat.get("allLocations") or []) or None,
            description=desc.strip(),
            posted_at=_ts(j.get("createdAt")),
            employment_type=cat.get("commitment"),
            workplace=j.get("workplaceType"),          # remote / hybrid / on-site / unspecified
            country=j.get("country"),
            salary_min=sal.get("min"), salary_max=sal.get("max"),
            salary_currency=sal.get("currency"),
            salary_period={"per-year-salary": "year", "per-hour-wage": "hour",
                           "per-month-salary": "month"}.get(sal.get("interval"), sal.get("interval")),
            raw={k: j.get(k) for k in ("id", "text", "hostedUrl", "categories", "createdAt",
                                       "workplaceType", "country", "salaryRange")},
            full=j,
        ))
    return out


def ashby_pay(comp: dict | None) -> dict | None:
    """Base pay from an Ashby compensation block. The summary shows the first tier only (Cohere, Dec 22, 2026: CA$ on a
    San Francisco job that also has US tiers), so when it is not in US dollars the first US dollar tier is used."""
    comp = comp or {}
    pay = [x for x in comp.get("summaryComponents") or [] if x.get("compensationType") == "Salary"]
    if pay and (pay[0].get("currencyCode") or "USD") != "USD":
        us = [x for t in comp.get("compensationTiers") or [] for x in t.get("components") or []
              if x.get("compensationType") == "Salary" and x.get("currencyCode") == "USD"]
        pay = us or pay
    if not pay:
        return None
    x = pay[0]
    return {"salary_min": x.get("minValue"), "salary_max": x.get("maxValue"), "salary_currency": x.get("currencyCode"),
            "salary_period": {"1 YEAR": "year", "1 HOUR": "hour", "1 MONTH": "month"}.get(x.get("interval"), x.get("interval"))}


def fetch_ashby(slug: str, session: requests.Session, etag: str | None = None) -> list[Posting]:
    data = _get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true", session, etag=etag)
    out = []
    for j in data.get("jobs", []):
        if j.get("isListed") is False:
            continue
        addr = ((j.get("address") or {}).get("postalAddress") or {})
        pay = ashby_pay(j.get("compensation")) or {}
        wp = j.get("workplaceType") or ("Remote" if j.get("isRemote") else None)
        out.append(Posting(
            ats_job_id=str(j.get("id") or j.get("jobUrl")),
            title=(j.get("title") or "").strip(),
            source_url=j.get("jobUrl"),
            location_raw=j.get("location"),
            description=j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml")),
            posted_at=_ts(j.get("publishedAt")),
            employment_type=j.get("employmentType"),
            workplace=wp,
            country=addr.get("addressCountry"),
            region=addr.get("addressRegion"),
            city=addr.get("addressLocality"),
            salary_min=pay.get("salary_min"), salary_max=pay.get("salary_max"),
            salary_currency=pay.get("salary_currency"), salary_period=pay.get("salary_period"),
            raw={k: j.get(k) for k in ("id", "title", "jobUrl", "location", "secondaryLocations",
                                       "isRemote", "workplaceType", "employmentType", "publishedAt",
                                       "address", "compensation")},
            full=j,
        ))
    return out


# ---- Feeds added Dec 19: SmartRecruiters, Workable, Recruitee, Workday -------------------------
# List endpoints on these systems carry little or no description, so the full posting is fetched
# only for titles that pass the AI-operations title pre-filter (keeps nightly runs fast and polite).

def _hit(title: str) -> bool:
    from .nearby import match             # local imports: neither module imports ats at load time
    from .rules import prefilter
    return bool(prefilter(title) or match(title))


def fetch_smartrecruiters(slug: str, session: requests.Session) -> list[Posting]:
    base = f"https://api.smartrecruiters.com/v1/companies/{slug}/postings"
    out, offset = [], 0
    while True:
        data = _get(f"{base}?limit=100&offset={offset}", session)
        content = data.get("content") or []
        for j in content:
            loc = j.get("location") or {}
            title = (j.get("name") or "").strip()
            desc, url, d = "", f"https://jobs.smartrecruiters.com/{slug}/{j.get('id')}", None
            if _hit(title):
                try:
                    d = _get(f"{base}/{j['id']}", session)
                    secs = ((d.get("jobAd") or {}).get("sections") or {})
                    desc = "\n\n".join(html_to_text((secs.get(k) or {}).get("text"))
                                       for k in ("jobDescription", "qualifications", "additionalInformation", "companyDescription"))
                    url = d.get("postingUrl") or d.get("applyUrl") or url
                except FeedError:
                    pass
            out.append(Posting(
                ats_job_id=str(j.get("id")), title=title, source_url=url,
                location_raw=loc.get("fullLocation") or ", ".join(x for x in (loc.get("city"), loc.get("region"), loc.get("country")) if x) or None,
                description=desc.strip(), posted_at=_ts(j.get("releasedDate")),
                employment_type=(j.get("typeOfEmployment") or {}).get("label"),
                workplace="remote" if loc.get("remote") else ("hybrid" if loc.get("hybrid") else None),
                country=(loc.get("country") or "").upper() or None, region=loc.get("region"), city=loc.get("city"),
                raw={k: j.get(k) for k in ("id", "name", "refNumber", "releasedDate", "location", "typeOfEmployment",
                                           "experienceLevel", "department", "function")},
                full={"list": j, "detail": d} if d else j,
            ))
        offset += len(content)
        if not content or offset >= int(data.get("totalFound") or 0) or offset >= 2000:
            break
    return out


def fetch_workable(slug: str, session: requests.Session, etag: str | None = None) -> list[Posting]:
    data = _get(f"https://apply.workable.com/api/v1/widget/accounts/{slug}?details=true", session, etag=etag)
    out = []
    for j in data.get("jobs", []):
        locs = j.get("locations") or []
        first = locs[0] if locs else {}
        out.append(Posting(
            ats_job_id=str(j.get("shortcode") or j.get("id")), title=(j.get("title") or "").strip(),
            source_url=j.get("url") or j.get("shortlink"),
            location_raw=", ".join(x for x in (j.get("city"), j.get("state"), j.get("country")) if x) or None,
            description=html_to_text(j.get("description")),
            posted_at=_ts(j.get("published_on") or j.get("created_at")),
            employment_type=j.get("employment_type"),
            workplace="remote" if j.get("telecommuting") else None,
            country=first.get("countryCode") or j.get("country"), region=first.get("region") or j.get("state"),
            city=first.get("city") or j.get("city"),
            raw={k: j.get(k) for k in ("shortcode", "title", "url", "city", "state", "country", "locations",
                                       "telecommuting", "employment_type", "department", "published_on")},
            full=j,
        ))
    return out


def fetch_recruitee(slug: str, session: requests.Session, etag: str | None = None) -> list[Posting]:
    data = _get(f"https://{slug}.recruitee.com/api/offers/", session, etag=etag)
    out = []
    for j in data.get("offers", []):
        sal = j.get("salary") or {}
        out.append(Posting(
            ats_job_id=str(j.get("id")), title=(j.get("title") or "").strip(),
            source_url=j.get("careers_url") or j.get("url"),
            location_raw=j.get("location"),
            description=(html_to_text(j.get("description")) + "\n\n" + html_to_text(j.get("requirements"))).strip(),
            posted_at=_ts(j.get("published_at") or j.get("created_at")),
            employment_type=j.get("employment_type_code"),
            workplace="remote" if j.get("remote") else ("hybrid" if j.get("hybrid") else None),
            country=j.get("country_code"), region=j.get("state_code") or j.get("state_name"), city=j.get("city"),
            salary_min=_num(sal.get("min")), salary_max=_num(sal.get("max")), salary_currency=sal.get("currency"),
            salary_period={"year": "year", "month": "month", "hour": "hour"}.get(str(sal.get("period") or "").lower()),
            raw={k: j.get(k) for k in ("id", "title", "careers_url", "location", "country_code", "state_code", "city",
                                       "remote", "hybrid", "employment_type_code", "department", "published_at", "salary")},
            full=j,
        ))
    return out


def _num(v):
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


# Workday tenants list thousands of jobs; we search them for our title families instead of paging all.
WORKDAY_SEARCHES = ("AI operations", "AI agent", "agentic", "AI automation", "AI enablement", "AI ops")

# One extra search per board for the nearby titles (collector/nearby.py), first page only (sorted by relevance).
# Its results are marked nearby_only, so the main dataset sees exactly what it saw before.
WORKDAY_NEARBY_SEARCH = "forward deployed"


def fetch_workday(slug: str, session: requests.Session) -> list[Posting]:
    """slug = "tenant|wdN|site", e.g. "nvidia|wd5|NVIDIAExternalCareerSite"."""
    try:
        tenant, wd, site = slug.split("|")
    except ValueError:
        raise FeedError("workday slug must be tenant|wdN|site")
    host = f"https://{tenant}.{wd}.myworkdayjobs.com"
    api = f"{host}/wday/cxs/{tenant}/{site}"
    seen: dict[str, dict] = {}
    for q in WORKDAY_SEARCHES:
        offset = 0
        while offset < 200:
            data = _get(f"{api}/jobs", session, {"appliedFacets": {}, "limit": 20, "offset": offset, "searchText": q})
            posts = data.get("jobPostings") or []
            for j in posts:
                if j.get("externalPath"):
                    seen.setdefault(j["externalPath"], j)
            offset += len(posts)
            if not posts or offset >= int(data.get("total") or 0):
                break
    core = set(seen)
    try:
        extra = _get(f"{api}/jobs", session, {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": WORKDAY_NEARBY_SEARCH})
    except FeedError:                                  # must not cost the main dataset this board
        extra = {}
    for j in extra.get("jobPostings") or []:
        if j.get("externalPath"):
            seen.setdefault(j["externalPath"], j)
    out = []
    for path, j in seen.items():
        title = (j.get("title") or "").strip()
        desc, info = "", {}
        if _hit(title):
            try:
                info = (_get(f"{api}{path}", session) or {}).get("jobPostingInfo") or {}
                desc = html_to_text(info.get("jobDescription"))
            except FeedError:
                pass
        country = ((info.get("country") or {}).get("descriptor")) if isinstance(info.get("country"), dict) else None
        out.append(Posting(
            ats_job_id=path, title=title,                  # path is stable; req id kept in raw
            source_url=f"{host}/{site}{path}",
            location_raw=info.get("location") or j.get("locationsText"),
            description=desc, posted_at=_ts(info.get("startDate")),
            employment_type=info.get("timeType") or j.get("timeType"),
            workplace=info.get("remoteType") or j.get("remoteType"),
            country=country,
            raw={"externalPath": path, "title": title, "locationsText": j.get("locationsText"),
                 "postedOn": j.get("postedOn"), "bulletFields": j.get("bulletFields"),
                 "info": {k: info.get(k) for k in ("jobReqId", "location", "additionalLocations", "startDate",
                                                   "timeType", "remoteType", "country")}},
            full={"list": j, "info": info} if info else j,
            nearby_only=path not in core,
        ))
    return out


FETCHERS = {"greenhouse": fetch_greenhouse, "lever": fetch_lever, "ashby": fetch_ashby,
            "smartrecruiters": fetch_smartrecruiters, "workable": fetch_workable,
            "recruitee": fetch_recruitee, "workday": fetch_workday}


# Feeds that are one request per board, so a 304 Not Modified means the whole board is unchanged.
CONDITIONAL = {"greenhouse", "lever", "ashby", "workable", "recruitee"}


def fetch(ats_type: str, slug: str, session: requests.Session) -> list[Posting]:
    return fetch_conditional(ats_type, slug, session)[0]


def fetch_conditional(ats_type: str, slug: str, session: requests.Session,
                      etag: str | None = None) -> tuple[list[Posting], str | None]:
    """Returns (postings, ETag to send next time). Raises NotModified when the board is unchanged since etag."""
    try:
        fn = FETCHERS[ats_type]
    except KeyError:
        raise FeedError(f"unsupported ATS {ats_type}")
    _tl.etag = None
    try:
        if ats_type in CONDITIONAL:
            return fn(slug, session, etag=etag), _tl.etag
        return fn(slug, session), None
    except requests.RequestException as e:
        raise FeedError(f"network: {e}") from e
