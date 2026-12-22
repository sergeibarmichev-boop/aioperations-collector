from datetime import date, datetime, timezone

import pytest

from collector import nearby, nearby_feed as nf


def job(**k):
    return {"title": "Forward Deployed Engineer", "company_name": "Acme", "ats_slug": "acme", "source_url": "https://x/1",
            "city": "New York", "state": "NY", "remote": "onsite", "location_raw": "New York, NY", "salary_min": 180000,
            "salary_max": 220000, "salary_period": "year", "salary_currency": "USD", "description_raw": "",
            "posted_at": datetime(2026, 12, 20, tzinfo=timezone.utc), **k}


@pytest.mark.parametrize("title,want", [
    ("Forward Deployed Engineer", "none"), ("Sr. Forward Deployed Engineer", "senior"), ("Staff Forward Deployed Engineer", "senior"),
    ("Manager, Forward Deployed Engineering", "lead"), ("Senior Director, Forward Deployed Engineering", "lead"),
    ("Forward Deployed Software Engineer, New Grad", "early"), ("Forward Deployed Engineer Intern", "early"),
    ("Forward Deployed Engineer, Internal Tools", "none")])
def test_level_comes_from_the_title(title, want):
    assert nf.level(title) == want


def test_snapshot_counts_roles_companies_and_pay():
    jobs = [job(), job(city="Austin", state="TX"),                              # one role in two cities
            job(title="Staff Forward Deployed Engineer", company_name="Acme-LinkedIn", salary_min=300000, salary_max=300000),
            job(company_name="Beta", salary_min=60, salary_max=80, salary_period="hour", remote="remote")]
    s = nf.snapshot(jobs, date(2026, 12, 22))
    assert s["headline"] == {"open_jobs": 4, "open_roles": 3, "companies_hiring": 2, "remote_jobs": 1,
                             "median_pay": 200000, "with_salary": 3}
    assert len(s["jobs"]) == 4 and s["ages"]["buckets"][0] == ["Up to 7 days", 4]


def test_posting_text_is_counted_but_never_published():
    s = nf.snapshot([job(description_raw="Python and SQL. Secret sauce. Our agents."), job(description_raw="python")], date(2026, 12, 22))
    assert s["asks"]["Python"] == [2, 1] and s["asks"]["SQL"] == [1, 1] and s["asks"]["AI agents"] == [1, 1]
    assert "Secret sauce" not in str(s)


def test_employer_joins_a_linkedin_board():
    assert nearby.employer({"company_name": "SingleStore-LinkedIn", "ats_slug": "singlestore-linkedin"}) == "SingleStore"
    assert nearby.employer({"company_name": "LinkedIn", "ats_slug": "linkedin"}) == "LinkedIn"


@pytest.mark.parametrize("raw,want", [("NYC", "New York"), ("Nyc", "New York"), ("new york", "New York"), ("Hybrid - New York", "New York"),
                                      ("United States", None), (None, None), ("Austin", "Austin"), ("Washington D.C.", "Washington")])
def test_city_spelling(raw, want):
    assert nf.city(raw) == want


def test_record_starts_at_full_coverage():
    a, b, c = date(2026, 12, 22), date(2026, 12, 23), date(2026, 12, 24)
    assert nf.record_start({}) is None
    assert nf.record_start({a: 3000}) == a                              # day one is all there is
    assert nf.record_start({a: 3000, b: 5900, c: 6000}) == b            # day one covered half the boards: not in the line


def test_a_board_tracked_twice_counts_once():
    rows = [{"company_id": c, "ats_type": "ashby", "ats_slug": s, "ats_job_id": i} for c, s, i in
            [(9, "acme", "1"), (2, "Acme", "1"), (2, "Acme", "2"), (3, "beta", "1")]]
    assert sorted((r["company_id"], r["ats_job_id"]) for r in nearby.one_per_posting(rows)) == [(2, "1"), (2, "2"), (3, "1")]


@pytest.mark.parametrize("c,st,raw,want", [
    ("Chicago", "CA", "Chicago, Illinois; New York, New York; San Francisco, California", ("Chicago", "IL")),
    ("Miami", "MA", "Miami, Florida, United States; Needham, MA, United States", ("Miami", "FL")),
    ("Arlington", "CA", "Arlington, Virginia; San Francisco, CA", ("Arlington", "VA")),
    ("San Francisco", "NY", "San Francisco, New York", ("San Francisco", "CA")),
    ("Arlington", "TX", "Arlington, TX", ("Arlington", "TX")),
    ("Virginia", "VA", "Virginia, United States", (None, "VA")), ("New York City", "NY", "New York City", ("New York", "NY")),
    ("Washington", "DC", "Washington, D.C.", ("Washington", "DC")), ("Vancouver", "WA", "Vancouver, Washington", ("Vancouver", "WA")),
    ("Anywhere in the US", "DC", "Anywhere in the US, Washington, DC", (None, "DC")), (None, None, "Remote", (None, None))])
def test_city_and_state_belong_together(c, st, raw, want):
    assert nf.place({"city": c, "state": st, "location_raw": raw}) == want


def test_workday_payroll_code_is_not_part_of_the_name():
    assert nearby.employer({"company_name": "100 Salesforce", "ats_slug": "salesforce|wd12|x"}) == "Salesforce"
    assert nearby.employer({"company_name": "100 Thieves", "ats_slug": "100thieves"}) == "100 Thieves"
