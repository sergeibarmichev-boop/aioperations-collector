"""The sender must never mail twice, never mail stale numbers, and always carry an unsubscribe link and address.

The database tests need TEST_DATABASE_URL (a throwaway Postgres with sql/001, 003 and 016 applied)."""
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


def test_real_issue_has_the_marker():
    if not os.path.exists("data/export/site_jobs.json"):
        pytest.skip("needs a site export (kept in the private data repo)")
    body, _ = weekly_email.build(DAY, "first_ai_tool")
    assert body.count("{{unsubscribe}}") == 1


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
        c.execute("truncate subscribers, email_issues restart identity cascade")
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
