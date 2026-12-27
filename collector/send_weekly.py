"""Send the weekly email through Brevo (free plan: 300 emails a day).

Three steps, so nothing reaches subscribers without a person saying yes:
  draft  build the issue, copy new subscribers to the Brevo list, create the campaign as a draft,
         and send one test copy to EMAIL_TEST_TO
  send   send the draft for that date to the list (run only after the draft was approved)
  stats  copy unsubscribes back into subscribers and store the opens and clicks of past issues

An issue is one row in email_issues (sql/016). `send` refuses an issue that was already sent.

Env: SUPABASE_DB_PASSWORD, BREVO_API_KEY, EMAIL_TEST_TO, EMAIL_POSTAL_ADDRESS (US law requires a postal
address in the footer), EMAIL_FROM (default weekly@aioperations.io).
Usage: python -m collector.send_weekly {draft|send|stats} [--date YYYY-MM-DD]
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
from datetime import date, datetime, timedelta, timezone

import psycopg
import requests

from . import db, weekly_email

API = "https://api.brevo.com/v3"
LIST_NAME = "aioperations.io weekly"
FREE_DAILY_LIMIT = 300
MAX_FEED_AGE = timedelta(hours=48)   # never mail numbers from a stopped collector as this week's


def env(name: str) -> str:
    v = os.environ.get(name, "").strip()
    if not v:
        raise SystemExit(f"Set {name}")
    return v


class Brevo:
    def __init__(self, key: str):
        self.s = requests.Session()
        self.s.headers.update({"api-key": key, "accept": "application/json"})

    def call(self, method: str, path: str, **kw) -> dict:
        r = self.s.request(method, API + path, timeout=60, **kw)
        if not r.ok:
            # Workflow logs are public: keep addresses that Brevo repeats in its message out of them.
            raise RuntimeError(f"Brevo {method} {path}: HTTP {r.status_code} {re.sub(r'[^ \"]+@[^ \"]+', '[email]', r.text[:300])}")
        return r.json() if r.content else {}

    def list_id(self) -> int:
        """The list for this site, created on first use. Other lists in the account are never touched."""
        offset = 0
        while True:
            page = self.call("GET", "/contacts/lists", params={"limit": 50, "offset": offset})
            for item in page.get("lists") or []:
                if item["name"] == LIST_NAME:
                    return item["id"]
            offset += 50
            if offset >= page.get("count", 0):
                break
        folders = self.call("GET", "/contacts/folders", params={"limit": 50, "offset": 0}).get("folders") or []
        folder = folders[0]["id"] if folders else self.call("POST", "/contacts/folders", json={"name": "aioperations.io"})["id"]
        return self.call("POST", "/contacts/lists", json={"name": LIST_NAME, "folderId": folder})["id"]


def sync_unsubscribes(conn, brevo: Brevo, list_id: int) -> int:
    """People who used the unsubscribe link (or bounced for good) stop being active in the dataset too."""
    gone, offset = [], 0
    while True:
        page = brevo.call("GET", f"/contacts/lists/{list_id}/contacts", params={"limit": 500, "offset": offset})
        contacts = page.get("contacts") or []
        gone += [c["email"].lower() for c in contacts if c.get("emailBlacklisted")]
        offset += len(contacts)
        if not contacts or offset >= page.get("count", 0):
            break
    n = conn.execute("update subscribers set status = 'unsubscribed', provider_synced_at = null where status = 'active' and email = any(%s) "
                     "and provider_synced_at is not null", (gone,)).rowcount
    conn.commit()
    return n


def sync_subscribers(conn, brevo: Brevo, list_id: int) -> int:
    """Copy active subscribers that Brevo does not have yet. Someone who unsubscribed and then signed up
    again on the site is copied again and unblocked, because that is new consent."""
    rows = conn.execute("select id, email from subscribers where status = 'active' and provider_synced_at is null "
                        "order by id").fetchall()
    for sid, email in rows:
        got = brevo.call("POST", "/contacts", json={"email": email, "listIds": [list_id], "updateEnabled": True,
                                                       "emailBlacklisted": False})
        conn.execute("update subscribers set provider_id = coalesce(%s, provider_id), provider_synced_at = now() where id = %s",
                     (str(got["id"]) if got.get("id") else None, sid))
        conn.commit()
    return len(rows)


ADDRESS_MISSING = "[mailing address to be added before sending]"


def finish_html(body: str, address: str) -> str:
    """Put Brevo's unsubscribe link and the postal address where weekly_email.build left its marker."""
    marker = "{{unsubscribe}}"
    if body.count(marker) != 1:
        raise SystemExit("The issue must have exactly one {{unsubscribe}} marker")
    link = '<a href="{{ unsubscribe }}" style="color:#6f6c64;">Unsubscribe in one click</a>'
    return body.replace(marker, f"{link}.<br>aioperations.io, {html.escape(address)}")


def check_fresh(exported_at: str, now: datetime | None = None) -> None:
    age = (now or datetime.now(timezone.utc)) - datetime.fromisoformat(exported_at.replace("Z", "+00:00"))
    if age > MAX_FEED_AGE:
        raise SystemExit(f"The job data is {age.days} days old ({exported_at}). Run the collector first.")


def draft(conn, brevo: Brevo, day: date, poll_key: str) -> None:
    row = conn.execute("select status, campaign_id from email_issues where issue_date = %s", (day,)).fetchone()
    if row and row[0] != "draft":
        raise SystemExit(f"Issue {day} is already {row[0]}")
    feed = weekly_email.load_feed(conn)
    check_fresh(feed["exported_at"])
    first = conn.execute("select not exists (select 1 from email_issues where status = 'sent')").fetchone()[0]
    body, meta = weekly_email.build(day, poll_key, feed, weekly_email.load_last_week(conn, day), first)
    # Without an address the test copy can still be looked at; send() refuses to mail it to subscribers.
    body = finish_html(body, os.environ.get("EMAIL_POSTAL_ADDRESS") or ADDRESS_MISSING)
    list_id = brevo.list_id()
    print("unsubscribed since last time:", sync_unsubscribes(conn, brevo, list_id))
    print("new subscribers copied:", sync_subscribers(conn, brevo, list_id))
    campaign = {"name": f"Weekly {day}", "subject": meta["subject"], "htmlContent": body,
                "sender": {"name": "AI Operations Weekly", "email": os.environ.get("EMAIL_FROM") or "weekly@aioperations.io"}}
    # Brevo refuses a campaign whose list is empty; send() sets the recipients anyway.
    if conn.execute("select exists (select 1 from subscribers where status = 'active')").fetchone()[0]:
        campaign["recipients"] = {"listIds": [list_id]}
    campaign_id = row and row[1]
    if campaign_id:
        brevo.call("PUT", f"/emailCampaigns/{campaign_id}", json=campaign)
    else:
        campaign_id = brevo.call("POST", "/emailCampaigns", json=campaign)["id"]
    conn.execute("""insert into email_issues (issue_date, subject, html, meta, campaign_id) values (%s,%s,%s,%s,%s)
                    on conflict (issue_date) do update set subject = excluded.subject, html = excluded.html,
                      meta = excluded.meta, campaign_id = excluded.campaign_id""",
                 (day, meta["subject"], body, json.dumps(meta), campaign_id))
    conn.commit()
    brevo.call("POST", f"/emailCampaigns/{campaign_id}/sendTest", json={"emailTo": [env("EMAIL_TEST_TO")]})
    conn.execute("update email_issues set tested_at = now() where issue_date = %s", (day,))
    conn.commit()
    print(f"draft {campaign_id} ready, test copy sent: {meta['subject']}")


def send(conn, brevo: Brevo, day: date) -> None:
    if conn.execute("select 1 from email_issues where issue_date = %s and position(%s in html) > 0",
                    (day, ADDRESS_MISSING)).fetchone():
        raise SystemExit("This issue has no mailing address in the footer. Add EMAIL_POSTAL_ADDRESS and run draft again.")
    list_id = brevo.list_id()
    sync_unsubscribes(conn, brevo, list_id)
    sync_subscribers(conn, brevo, list_id)
    n = conn.execute("select count(*) from subscribers where status = 'active'").fetchone()[0]
    if n == 0:
        print("No active subscribers yet; nothing sent.")
        return
    if n > FREE_DAILY_LIMIT:
        raise SystemExit(f"{n} subscribers is over Brevo's free {FREE_DAILY_LIMIT} a day; the list needs splitting over days.")
    ready = conn.execute("select campaign_id from email_issues where issue_date = %s and status = 'draft' "
                         "and tested_at is not null", (day,)).fetchone()
    if ready:
        brevo.call("PUT", f"/emailCampaigns/{ready[0]}", json={"recipients": {"listIds": [list_id]}})
    # Claim the issue before calling Brevo: if the call fails half way, a second run stops instead of mailing twice.
    row = conn.execute("update email_issues set status = 'sending', recipients = %s where issue_date = %s "
                       "and status = 'draft' and tested_at is not null returning campaign_id", (n, day)).fetchone()
    conn.commit()
    if not row:
        raise SystemExit(f"No tested draft for {day}, or it was already sent")
    brevo.call("POST", f"/emailCampaigns/{row[0]}/sendNow")
    conn.execute("update email_issues set status = 'sent', sent_at = now() where issue_date = %s", (day,))
    conn.commit()
    print(f"issue {day} sent to {n} subscribers")


def stats(conn, brevo: Brevo) -> None:
    """Also copies new signups, so the numbers below and the list at Brevo agree every time this runs."""
    list_id = brevo.list_id()
    print("unsubscribed:", sync_unsubscribes(conn, brevo, list_id))
    print("new subscribers copied:", sync_subscribers(conn, brevo, list_id))
    print("subscribers by status:", dict(conn.execute("select status, count(*) from subscribers group by 1 order by 1").fetchall()))
    for day, campaign_id in conn.execute("select issue_date, campaign_id from email_issues where status = 'sent' "
                                         "and sent_at > now() - interval '35 days'").fetchall():
        got = brevo.call("GET", f"/emailCampaigns/{campaign_id}", params={"statistics": "globalStats"})
        s = (got.get("statistics") or {}).get("globalStats") or {}
        conn.execute("update email_issues set stats = %s, stats_at = now() where issue_date = %s", (json.dumps(s), day))
        conn.commit()
        print(day, {k: s.get(k) for k in ("sent", "delivered", "uniqueViews", "uniqueClicks", "unsubscriptions")})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=["draft", "send", "stats"])
    ap.add_argument("--date", help="Issue date (default: next Friday)")
    ap.add_argument("--poll-key", default="first_ai_tool", choices=sorted(weekly_email.POLLS))
    args = ap.parse_args()
    day = date.fromisoformat(args.date) if args.date else weekly_email.next_friday(date.today())
    brevo = Brevo(env("BREVO_API_KEY"))
    with psycopg.connect(db.dsn()) as conn:
        if args.step == "draft":
            draft(conn, brevo, day, args.poll_key)
        elif args.step == "send":
            send(conn, brevo, day)
        else:
            stats(conn, brevo)


if __name__ == "__main__":
    main()
