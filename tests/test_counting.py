import pytest
import json
import os
from datetime import date

from collector import counting, history, index_snapshot, scope
from collector.export_jobs import site_row

EXPORT = os.path.join(os.path.dirname(__file__), "..", "data", "export")


def job(**kw):
    return {"id": 1, "title": "AI Operations Lead", "title_normalized": None, "company_name": "Acme", "ats_slug": "acme",
            "employer_name": None, "role_family": "lead", "remote": "remote", "salary_min": None, "salary_max": None,
            "salary_period": None, "salary_currency": None} | kw


def test_same_role_in_two_cities_is_one_role_two_postings():
    h = counting.headline([job(title="AI Operations Lead (West)"), job(title="AI Operations Lead (East)")])
    assert (h["open_jobs"], h["open_roles"], h["companies_hiring"]) == (2, 1, 1)


def test_investor_board_counts_the_portfolio_company():
    h = counting.headline([job(company_name="Pear VC", employer_name="Gryps"), job(company_name="Pear VC", employer_name="Other")])
    assert (h["open_roles"], h["companies_hiring"]) == (2, 2)


def test_median_pay_leaves_out_hourly_and_other_currencies():
    h = counting.headline([job(salary_min=100000, salary_max=200000, salary_period="year"),
                           job(salary_min=40, salary_max=60, salary_period="hour"),
                           job(salary_min=300000, salary_max=300000, salary_period="year", salary_currency="CAD")])
    assert (h["median_pay"], h["with_salary"]) == (150000, 1)


def test_archived_export_gives_the_same_headline_in_every_reader(tmp_path):
    """Site feed, daily record and Hiring Index must agree on the Dec 20, 2026 export."""
    src = os.path.join(EXPORT, "open_jobs.json")
    if not os.path.exists(src):
        pytest.skip("archived export is kept in the private data repo")
    with open(src) as f:
        rows = [r for r in json.load(f)["jobs"] if scope.track(r["role_family"]) == "ops"]
    h = counting.headline(rows)
    feed = [site_row(r) for r in rows]
    assert h["open_jobs"] == len(feed)
    assert h["open_roles"] == len({r["rk"] for r in feed})
    assert h["companies_hiring"] == len({r["c"] for r in feed})
    ix = index_snapshot.build(src, 1, "2027-01")["headline"]
    assert {k: ix[k] for k in ("open_jobs", "open_roles", "companies_hiring", "with_salary")} == \
           {k: h[k] for k in ("open_jobs", "open_roles", "companies_hiring", "with_salary")}


def test_published_index_wins_for_its_day():
    assert history.published_headline(date(2026, 12, 19)) == {"open_jobs": 79, "open_roles": 70, "companies_hiring": 60}
    assert history.published_headline(date(2026, 12, 20)) == {}


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn

    def execute(self, sql, args=None):
        self.conn.log.append(sql)
        self.row = {"ok": self.conn.ran} if "collector_runs" in sql else {"value": self.conn.version}

    def fetchone(self):
        return self.row


class FakeConn:
    def __init__(self, ran, version):
        self.ran, self.version, self.log = ran, version, []

    def cursor(self, **_):
        return FakeCursor(self)


def test_missed_day_is_never_filled_in():
    c = FakeConn(ran=False, version=None)
    assert history.freeze_day(c, date(2026, 12, 21)) == 0
    assert not any("update daily_stats" in q for q in c.log)


def test_older_code_never_overwrites_newer_rules():
    c = FakeConn(ran=True, version=counting.RULES_VERSION + 1)
    assert history.freeze_day(c, date(2026, 12, 20)) == 0
    assert not any("update daily_stats" in q for q in c.log)


def test_workday_slug_shows_the_tenant_only():
    assert counting.display_name(None, "verizon|wd12|verizon-careers") == "Verizon"


def test_company_names_the_boards_spell_wrong():
    assert counting.display_name("Abbvie", "abbvie") == "AbbVie"
    assert counting.display_name(None, "formenergy") == "Form Energy"
    assert counting.display_name("Acme", "acme2") == "Acme"
