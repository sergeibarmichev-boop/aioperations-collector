"""Rules corrected on Dec 22, 2026 after every listed job was compared with its original posting."""
import pytest

from collector import ats, names, recheck, rules
from collector.edits import is_edit


@pytest.mark.parametrize("location, workplace, remote", [
    ("New York, NY", None, None),                       # a city says nothing about the arrangement
    ("San Francisco, CA", "OnSite", "onsite"),
    ("San Francisco Office", None, "onsite"),
    ("Hybrid - Dallas", None, "hybrid"),
    ("US, Remote", None, "remote"),
])
def test_silence_is_not_onsite(location, workplace, remote):
    assert rules.parse_location(location, None, None, workplace)["remote"] == remote


@pytest.mark.parametrize("text, expected", [
    ("This is a fully remote position within the US.", "remote"),
    ("It is not a remote position.", None),
    ("We expect you in our New York office. #LI-Hybrid", "hybrid"),
    ("You will work 3 days per week in the office.", "hybrid"),
    ("This role is on-site in Austin.", "onsite"),
    ("We are a remote-first company with hybrid cloud products.", None),
    ("", None),
])
def test_work_arrangement(text, expected):
    assert rules.work_arrangement("AI Operations Manager", text) == expected


PLACES = ("McLean, VA: $197,300 - $225,100 for Lead\n\nNew York, NY: $215,200 - $245,600 for Lead\n\n"
          "Richmond, VA: $179,400 - $204,700 for Lead")


@pytest.mark.parametrize("city, state, low", [("New York", "NY", 215200), ("McLean", "VA", 197300),
                                              ("Richmond", "VA", 179400), ("Austin", "TX", 197300)])
def test_pay_for_the_jobs_own_place(city, state, low):
    assert rules.parse_salary(PLACES, city, state)["salary_min"] == low


def test_pay_forms():
    assert rules.parse_salary("pay is between $246,000 USD and $369,000 USD")["salary_max"] == 369000
    assert rules.parse_salary("CA$175,000 - CA$385,000") is None
    levels = rules.parse_salary("Level 1: $110,000 - $130,000 Level 2: $125,000 - $160,000")
    assert (levels["salary_min"], levels["salary_max"]) == (110000, 160000)


def test_ashby_us_tier_beats_a_foreign_first_tier():
    def tier(cur, lo, hi):
        return {"compensationType": "Salary", "currencyCode": cur, "minValue": lo, "maxValue": hi, "interval": "1 YEAR"}
    comp = {"summaryComponents": [tier("CAD", 175000, 385000)],
            "compensationTiers": [{"components": [tier("CAD", 175000, 385000)]}, {"components": [tier("USD", 140000, 325000)]}]}
    assert ats.ashby_pay(comp) == {"salary_min": 140000, "salary_max": 325000, "salary_currency": "USD", "salary_period": "year"}
    assert ats.ashby_pay(None) is None


def test_names_and_cities():
    assert names.drop_entity_number("9107 Verizon Corp Rsrcs Group", "verizon|wd12|x") == "Verizon Corp Rsrcs Group"
    assert names.drop_entity_number("2020 Companies", "2020companies|wd1|x") == "2020 Companies"
    assert rules.clean_city("Sf") == "San Francisco"
    assert rules.clean_city("New York City") == "New York"
    assert rules.clean_city("Pari") == "New York"      # employer typo (Omnea)


def test_investor_is_not_a_tool():
    assert rules.find_tools("Backed by Salesforce Ventures") == []
    assert rules.find_tools("You will run Salesforce") == ["Salesforce"]


def test_our_new_reading_is_not_an_employer_edit():
    assert not is_edit("salary_min", 179400, 215200, True, "parsed")
    assert is_edit("salary_min", 179400, 215200, False, "parsed")
    assert is_edit("salary_min", 179400, 215200, True, "posted")
    assert not is_edit("remote", None, "remote", True, "none")
    assert is_edit("remote", "hybrid", "remote", True, "none")
    assert not is_edit("salary_min", 120000, None, False, "posted")


def test_recheck_never_drops_known_pay_or_a_read_arrangement():
    job = {"location_raw": "Austin, TX", "ats_type": "greenhouse", "title": "AI Operations Lead", "description_raw": "",
           "remote": "hybrid", "city": "Austin", "state": "TX", "pay_transparency_state": False, "salary_source": "parsed",
           "salary_min": 100, "salary_max": 200, "salary_currency": "USD", "salary_period": "year", "raw": None, "us_eligible": True, "country": "US"}
    assert recheck.corrections(job) == {}
    assert recheck.corrections({**job, "remote": "onsite"}) == {"remote": None}


def test_model_onsite_guess_is_not_stored():
    from collector import run

    class Cur:
        def execute(self, sql, params):
            self.params = params
    out = dict(in_scope=True, scope_reason="", confidence=1, title_normalized="", role_family="lead", level="senior",
               us_eligible=True, state=None, employment_type=None, salary_min=None, tools=[], employer=None)
    for said, stored in (("onsite", None), ("hybrid", "hybrid"), ("remote", "remote")):
        cur = Cur()
        run.apply_classification(cur, 1, {**out, "remote": said}, {"us_eligible": True, "remote": None})
        assert cur.params.get("remote") == stored


def test_nearby_recheck_keeps_what_the_feed_said():
    from collector import recheck
    row = dict(id=1, company_id=1, name="X", title="Forward Deployed Engineer", location_raw="Austin, TX", city="Austin",
               state="TX", remote="onsite", salary_min=None, salary_max=None, salary_currency=None, salary_period=None,
               salary_source="none", pay_transparency_state=None, description_raw="Build things.", ats_type="nearby", raw=None, us_eligible=True, country="US")

    class Conn:
        def __init__(self, board):
            self.board, self.writes = board, []

        def execute(self, sql, params=None):
            if params:
                self.writes.append(params)
            return self

        def fetchall(self):
            return [{**row, "board": self.board}]
    for board, writes in (("ashby", 0), ("lever", 0), ("workday", 0), ("greenhouse", 1)):
        conn = Conn(board)
        recheck.nearby(conn, True)
        assert len(conn.writes) == writes, board


def test_recheck_takes_a_job_abroad_out_of_the_us_lists():
    job = {"location_raw": "Canada, US, United States", "description_raw": "", "us_eligible": True, "country": "US", "state": None,
           "pay_transparency_state": None}
    assert recheck.corrections(job) == {"us_eligible": False, "country": "CA"}
