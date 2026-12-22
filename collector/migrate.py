"""Apply one SQL migration file to the Supabase database.

Usage: python -m collector.migrate sql/002_more_ats.sql [--wait-minutes 45]

A migration that alters a busy table (companies, jobs) needs a moment when no collector or names run
holds a lock on it. Files set a short lock_timeout; this script then retries quietly inside the same
run until the lock is free (default up to 45 minutes) instead of failing, so one dispatch = one run
and at most one notification.
"""
import argparse
import time

import psycopg

from . import db

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("--wait-minutes", type=float, default=45)
    args = ap.parse_args()
    sql = open(args.file, encoding="utf-8").read()
    deadline = time.monotonic() + args.wait_minutes * 60
    attempt = 0
    while True:
        attempt += 1
        try:
            with psycopg.connect(db.dsn()) as conn:
                conn.execute(sql)
            print(f"applied {args.file} (attempt {attempt})")
            break
        except (psycopg.errors.LockNotAvailable, psycopg.errors.QueryCanceled) as e:
            if time.monotonic() > deadline:
                raise SystemExit(f"gave up after {attempt} attempts: {e.__class__.__name__} (a long run holds the lock)")
            print(f"attempt {attempt}: table busy ({e.__class__.__name__}); retrying in 20 s", flush=True)
            time.sleep(20)
