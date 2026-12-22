"""The sender must never mail twice, never mail stale numbers, and always carry an unsubscribe link and address.

The database tests need TEST_DATABASE_URL (a throwaway Postgres with every file in sql/ applied)."""
import json
import os
from datetime import date, datetime, timezone

import pytest

from collector import send_weekly as sw, weekly_email

DAY = date(2026, 12, 25)


class FakeBrevo(sw.Brevo):
    def __init__(self, blacklisted=()):
        self.calls, self.blacklisted, self.contacts = [], set(blacklisted), []

    def call(self, method, path, **kw):
        self.calls.append((method, path, kw))
        if path == "/contacts/lists" and method == "GET":
            return {"count": 1, "lists": [{"id": 7, "name": sw.LIST_NAME}]}
        if path == "/contacts/lists/7/contacts":
            off = kw["params"]["offset"]
            return {"count": len(self.contacts), "contacts": [
                {"email": e, "emailBlacklisted": e in self.blacklisted} for e in self.contacts[off:]]}
        if path == "/contacts":
            self.contacts.append(kw["json"]["email"])
            return {"id": len(self.contacts)}
        return {"id": 99} if (method, path) == ("POST", "/emailCampaigns") else {}

    def sent(self):
        return [c for c in self.calls if c[1].endswith("/sendNow")]


def test_footer_has_unsubscribe_and_address():
    out = sw.finish_html("<p>x. {{unsubscribe}}</p>", "1 Main St <Tampa>")
    assert '<a href="{{ unsubscribe }}"' in out and "1 Main St &lt;Tampa&gt;" in out and "{{unsubscribe}}" not in out
    with pytest.raises(SystemExit):
        sw.finish_html("<p>no marker</p>", "1 Main St")


def job(i, title, first, **kw):
    return {"id": i, "s": f"job-{i}", "t": title, "c": f"Company {i}", "rk": f"company {i}|x", "tr": "ops", "first": first,
            "smin": 100000, "smax": 140000, "sp": "year", **kw}


FEED = {"exported_at": "2026-12-25T05:00:00Z", "companies_tracked": 10,
        "jobs": [job(1, "Old Job", "2026-12-10"), job(2, "New Job", "2026-12-22"), job(3, "Builder", "2026-12-22", tr="eng")]}


def test_first_issue_lists_the_board():
    body, meta = weekly_email.build(DAY, "first_ai_tool", FEED, None, True)
    assert body.count("{{unsubscribe}}") == 1
    assert "Old Job" in body and "New Job" in body and "Builder" not in body
    assert meta["new_jobs"] == 2 and "vs last week" not in body


def test_later_issue_lists_only_the_week():
    last_week = [job(1, "Old Job", "2026-12-10"), job(9, "Gone Job", "2026-12-01")]
    body, meta = weekly_email.build(DAY, "first_ai_tool", FEED, last_week, False)
    assert "New Job" in body and "Old Job" not in body
    assert meta["new_jobs"] == 1 and meta["closed"] == 1 and "first issue" not in body


def test_stale_data_is_refused():
    now = datetime(2026, 12, 25, 11, tzinfo=timezone.utc)
    sw.check_fresh("2026-12-25T05:00:00Z", now)
    with pytest.raises(SystemExit):
        sw.check_fresh("2026-12-20T15:07:11Z", now)


@pytest.fixture
def conn(monkeypatch):
    monkeypatch.setattr(sw, "check_fresh", lambda *a, **k: None)   # the export in the repo is not from today
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL not set")
    import psycopg
    with psycopg.connect(url) as c:
        c.execute("truncate subscribers, email_issues, companies, site_feed restart identity cascade")
        c.execute("insert into site_feed values (1, now(), 3, %s)", (json.dumps(FEED),))
        c.commit()
        yield c


@pytest.fixture(autouse=True)
def settings(monkeypatch):
    monkeypatch.setenv("EMAIL_POSTAL_ADDRESS", "1 Main St")
    monkeypatch.setenv("EMAIL_TEST_TO", "owner@example.com")


def add(conn, *emails):
    for e in emails:
        conn.execute("insert into subscribers (email) values (%s)", (e,))
    conn.commit()


def test_draft_then_send_once(conn):
    add(conn, "a@example.com", "b@example.com")
    b = FakeBrevo()
    sw.draft(conn, b, DAY, "first_ai_tool")
    assert not b.sent()
    sw.draft(conn, b, DAY, "first_ai_tool")   # a rebuilt draft updates the same campaign
    assert len([c for c in b.calls if c[:2] == ("POST", "/emailCampaigns")]) == 1
    sw.send(conn, b, DAY)
    assert len(b.sent()) == 1
    for again in (lambda: sw.send(conn, b, DAY), lambda: sw.draft(conn, b, DAY, "first_ai_tool")):
        with pytest.raises(SystemExit):
            again()
    assert len(b.sent()) == 1


def test_failed_send_is_not_repeated(conn):
    add(conn, "a@example.com")
    b = FakeBrevo()
    sw.draft(conn, b, DAY, "first_ai_tool")
    real = b.call
    b.call = lambda m, p, **k: (_ for _ in ()).throw(RuntimeError("timeout")) if p.endswith("/sendNow") else real(m, p, **k)
    with pytest.raises(RuntimeError):
        sw.send(conn, b, DAY)
    b.call = real
    with pytest.raises(SystemExit):
        sw.send(conn, b, DAY)
    assert not b.sent()


def test_no_send_without_draft_or_subscribers(conn):
    b = FakeBrevo()
    sw.send(conn, b, DAY)
    add(conn, "a@example.com")
    with pytest.raises(SystemExit):
        sw.send(conn, b, DAY)
    assert not b.sent()


def test_no_address_means_test_copy_only(conn, monkeypatch):
    add(conn, "a@example.com")
    b = FakeBrevo()
    monkeypatch.setenv("EMAIL_POSTAL_ADDRESS", "")   # how a missing secret looks in a workflow
    sw.draft(conn, b, DAY, "first_ai_tool")
    assert b.calls[-1][1].endswith("/sendTest")
    with pytest.raises(SystemExit):
        sw.send(conn, b, DAY)
    assert not b.sent()
    monkeypatch.setenv("EMAIL_POSTAL_ADDRESS", "1 Main St")
    sw.draft(conn, b, DAY, "first_ai_tool")
    sw.send(conn, b, DAY)
    assert len(b.sent()) == 1


def test_draft_with_no_subscribers_gets_its_recipients_at_send(conn):
    b = FakeBrevo()
    sw.draft(conn, b, DAY, "first_ai_tool")
    made = [c for c in b.calls if c[:2] == ("POST", "/emailCampaigns")]
    assert "recipients" not in made[0][2]["json"]     # Brevo answers 400 for an empty list
    add(conn, "a@example.com")
    sw.send(conn, b, DAY)
    assert b.calls[-2][:2] == ("PUT", "/emailCampaigns/99") and b.calls[-2][2]["json"]["recipients"] == {"listIds": [7]}
    assert len(b.sent()) == 1


def test_unsubscribe_comes_back_to_the_dataset(conn):
    add(conn, "a@example.com", "b@example.com")
    b = FakeBrevo(blacklisted=["b@example.com"])
    sw.sync_subscribers(conn, b, 7)
    assert sw.sync_unsubscribes(conn, b, 7) == 1
    assert conn.execute("select email from subscribers where status = 'active'").fetchall() == [("a@example.com",)]
    # signing up again on the site is new consent: the person is copied again and unblocked
    conn.execute("update subscribers set status = 'active' where email = 'b@example.com'")
    sw.sync_unsubscribes(conn, b, 7)
    assert sw.sync_subscribers(conn, b, 7) == 1
    assert b.calls[-1][2]["json"]["emailBlacklisted"] is False


def test_brevo_errors_do_not_leak_addresses(monkeypatch):
    b = sw.Brevo("key")

    class Answer:
        ok, status_code, text = False, 400, '{"message":"someone@example.com is invalid"}'

    monkeypatch.setattr(b.s, "request", lambda *a, **k: Answer())
    with pytest.raises(RuntimeError) as e:
        b.call("POST", "/contacts", json={})
    assert "example.com" not in str(e.value) and "400" in str(e.value)


def test_last_week_comes_from_the_nightly_snapshots(conn):
    assert weekly_email.load_last_week(conn, DAY) is None
    cid = conn.execute("insert into companies (name, ats_type, ats_slug) values ('Acme', 'greenhouse', 'acme') returning id").fetchone()[0]
    def add_job(key, family, seen):
        jid = conn.execute("""insert into jobs (company_id, ats_job_id, title, role_family, in_scope, us_eligible, confidence, first_seen, last_seen)
                              values (%s, %s, %s, %s, true, true, 0.9, '2026-12-10', %s) returning id""", (cid, key, key, family, seen)).fetchone()[0]
        conn.execute("insert into job_snapshots (job_id, seen_at) values (%s, %s)", (jid, seen))
    add_job("Ops A", "manager", "2026-12-17")        # the night of the 18th was missed: the 17th counts
    add_job("Eng B", "agentic_engineer", "2026-12-17")
    add_job("Ops C", "analyst", "2026-12-12")        # closed before that night
    conn.execute("update jobs set closed_at = '2026-12-14' where ats_job_id = 'Ops C'")
    assert [j["t"] for j in weekly_email.load_last_week(conn, DAY)] == ["Ops A"]
