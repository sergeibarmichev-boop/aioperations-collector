"""Daily second copy of the whole database, tested before it is stored.

  python -m collector.backup run             dump, restore into an empty test database, compare every table, upload
  python -m collector.backup run --dry-run   the same without the upload
  python -m collector.backup restore FILE    load a copy into the EMPTY database at RESTORE_DSN

A copy is one pg_dump file of the "public" schema, which holds everything this project stores (the other
Supabase schemas hold only Supabase's own bookkeeping). It is uploaded as an asset of a monthly release
("db-YYYY-MM") in the PRIVATE data repo, next to a manifest with the row count and content hash of every table.
Copies are never deleted. How to get the data back: docs/RESTORE.md.

The copy holds subscriber emails and this repo's logs are public, so nothing from the rows, no table
counts and no raw pg_dump/pg_restore output is ever printed.

Env: SUPABASE_DB_PASSWORD, SUPABASE_REF, SUPABASE_POOLER_HOST (or DATABASE_URL); RESTORE_DSN (empty database);
     BACKUP_REPO (private repo) and ARCHIVE_TOKEN (contents: write there) for the upload;
     PG_TOOLS: optional command prefix for pg_dump/pg_restore, e.g. "docker run ... postgres:17".
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone

import psycopg
import requests
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.types.json import Jsonb

from . import db

API = "https://api.github.com"
UPLOADS = "https://uploads.github.com"
# roles the dump's grants and policies name; Supabase has them, a plain Postgres does not
ROLES = ("anon", "authenticated", "service_role")
# already in every database, or owned by Supabase itself: left out of a restore
SKIP_ENTRIES = re.compile(r"^\d+; \d+ \d+ (SCHEMA - public |COMMENT - SCHEMA public |DEFAULT ACL )")


class BackupError(Exception):
    """Message is safe for the public log."""


def tool(name: str, dsn: str, *args: str) -> str:
    """Run pg_dump/pg_restore; the password travels in the environment, never on the command line."""
    info = conninfo_to_dict(dsn)
    env = {**os.environ, "PGPASSWORD": str(info.pop("password", ""))}
    cmd = [*shlex.split(os.environ.get("PG_TOOLS", "")), name, "--dbname", make_conninfo(**info), *args]
    r = subprocess.run(cmd, env=env, capture_output=True, text=True)
    if r.returncode:
        # stderr can quote rows, so only name the objects that failed
        objects = re.findall(r"from TOC entry \d+; \d+ \d+ ([A-Z ]+ \S+ \S+)", r.stderr)
        raise BackupError(f"{name} failed with code {r.returncode}" + (f" at: {', '.join(objects[:5])}" if objects else ""))
    return r.stdout


def fingerprint(conn) -> dict:
    """What a faithful copy must match: every table's row count and content hash, and the other objects."""
    # text forms must not depend on server settings
    conn.execute("set local timezone = 'UTC'")
    conn.execute("set local datestyle = 'ISO, YMD'")
    conn.execute("set local intervalstyle = 'postgres'")
    conn.execute("set local extra_float_digits = 1")
    conn.execute("set local bytea_output = 'hex'")
    tables = {}
    for (name,) in conn.execute("""select c.relname from pg_class c where c.relnamespace = 'public'::regnamespace
                                   and c.relkind = 'r' order by 1""").fetchall():
        n, h = conn.execute(sql.SQL("select count(*), coalesce(sum(hashtextextended(t::text, 0)::numeric), 0)::text "
                                    "from public.{} t").format(sql.Identifier(name))).fetchone()
        tables[name] = {"rows": n, "hash": h}
    count = lambda q: conn.execute(q).fetchone()[0]
    objects = {
        "views": count("select count(*) from pg_views where schemaname = 'public'"),
        "indexes": count("select count(*) from pg_indexes where schemaname = 'public'"),
        "functions": count("""select count(*) from pg_proc p where pronamespace = 'public'::regnamespace
                              and not exists (select 1 from pg_depend d where d.objid = p.oid and d.deptype = 'e')"""),
        "policies": count("select count(*) from pg_policies where schemaname = 'public'"),
        "triggers": count("""select count(*) from pg_trigger t join pg_class c on c.oid = t.tgrelid
                             where c.relnamespace = 'public'::regnamespace and not t.tgisinternal"""),
        "constraints": count("""select count(*) from pg_constraint
                                where connamespace = 'public'::regnamespace and contype in ('p','u','f','c')"""),
        "sequences": {r[0]: r[1] for r in conn.execute(
            "select sequencename, last_value from pg_sequences where schemaname = 'public' order by 1")},
    }
    return {"tables": tables, "objects": objects}


def dump(dsn: str, path: str) -> dict:
    """Dump and fingerprint the same instant, so a collector run at the same time cannot cause a mismatch."""
    with psycopg.connect(dsn) as conn:
        conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        conn.read_only = True
        snapshot = conn.execute("select pg_export_snapshot()").fetchone()[0]
        prints = fingerprint(conn)
        tool("pg_dump", dsn, "--format=custom", "--schema=public", "--lock-wait-timeout=120s",
             f"--snapshot={snapshot}", f"--file={path}")
    return prints


def restore(dsn: str, path: str) -> None:
    """Load a copy into an empty database. Refuses a database that already has tables."""
    with psycopg.connect(dsn, autocommit=True) as conn:
        if conn.execute("select count(*) from pg_tables where schemaname = 'public'").fetchone()[0]:
            raise BackupError("the target database already has tables; restore only into an empty one")
        conn.execute("create schema if not exists extensions")
        conn.execute("create extension if not exists pgcrypto schema extensions")
        have = {r[0] for r in conn.execute("select rolname from pg_roles")}
        for role in ROLES:
            if role not in have:
                conn.execute(sql.SQL("create role {} nologin").format(sql.Identifier(role)))
    prefix = shlex.split(os.environ.get("PG_TOOLS", ""))
    r = subprocess.run([*prefix, "pg_restore", "--list", path], capture_output=True, text=True)
    if r.returncode:
        raise BackupError("the copy cannot be read")
    toc = path + ".toc"
    with open(toc, "w") as f:
        f.writelines(line + "\n" for line in r.stdout.splitlines() if not SKIP_ENTRIES.match(line))
    tool("pg_restore", dsn, "--exit-on-error", "--single-transaction", "--no-owner", f"--use-list={toc}", path)


def differences(a: dict, b: dict) -> list[str]:
    """Names of the tables and object kinds that differ (names only: this goes to the public log)."""
    names = set(a["tables"]) | set(b["tables"])
    out = [f"table {n}" for n in sorted(names) if a["tables"].get(n) != b["tables"].get(n)]
    out += [k for k in a["objects"] if k != "sequences" and a["objects"][k] != b["objects"].get(k)]
    # id counters ignore snapshots: a collector running during the dump moves them on, and the dump reads them
    # after the fingerprint. So the restored counter may be ahead, never behind or missing.
    sa, sb = a["objects"].get("sequences", {}), b["objects"].get("sequences", {})
    if set(sa) != set(sb) or any((sb[k] or 0) < (v or 0) for k, v in sa.items()):
        out.append("sequences")
    return out


def sha256(path: str) -> str:
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def upload(repo: str, token: str, now: datetime, paths: list[str]) -> str:
    hdr = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
    r = requests.get(f"{API}/repos/{repo}", headers=hdr, timeout=60)
    if r.status_code != 200:
        raise BackupError(f"cannot reach the backup repo (HTTP {r.status_code}); has ARCHIVE_TOKEN expired?")
    if not r.json().get("private"):
        raise BackupError("the backup repo is not private; nothing uploaded")
    tag = f"db-{now:%Y-%m}"
    r = requests.get(f"{API}/repos/{repo}/releases/tags/{tag}", headers=hdr, timeout=60)
    if r.status_code == 404:
        r = requests.post(f"{API}/repos/{repo}/releases", headers=hdr, timeout=60, json={
            "tag_name": tag, "name": f"Database copies {now:%Y-%m}", "prerelease": True,
            "body": "Daily full copies of the database (collector/backup.py). Never delete. "
                    "To restore: docs/RESTORE.md in aioperations-collector."})
    if r.status_code not in (200, 201):
        raise BackupError(f"cannot open the monthly release (HTTP {r.status_code})")
    release_id = r.json()["id"]
    for path in paths:
        for attempt in range(4):
            with open(path, "rb") as f:
                r = requests.post(f"{UPLOADS}/repos/{repo}/releases/{release_id}/assets", data=f, timeout=900,
                                  params={"name": os.path.basename(path)},
                                  headers={**hdr, "Content-Type": "application/octet-stream"})
            if r.status_code == 201:
                break
            time.sleep(10 * (attempt + 1))
        else:
            raise BackupError(f"upload failed (HTTP {r.status_code})")
        # read it back: the stored file must be the file that was tested
        r = requests.get(r.json()["url"], headers={**hdr, "Accept": "application/octet-stream"}, timeout=900)
        if r.status_code != 200 or hashlib.sha256(r.content).hexdigest() != sha256(path):
            raise BackupError("the uploaded copy does not match the tested one")
    return tag


def run(dry_run: bool) -> None:
    repo, token = os.environ.get("BACKUP_REPO"), os.environ.get("ARCHIVE_TOKEN")
    if not dry_run and not (repo and token):
        raise BackupError("BACKUP_REPO or ARCHIVE_TOKEN is not set, so there is nowhere to store the copy")
    now = datetime.now(timezone.utc)
    source, target = db.dsn(), os.environ["RESTORE_DSN"]
    with tempfile.TemporaryDirectory(prefix="aio-backup-") as folder:
        path = os.path.join(folder, f"aioperations-{now:%Y-%m-%dT%H%MZ}.dump")
        before = dump(source, path)
        restore(target, path)
        with psycopg.connect(target) as conn:
            after = fingerprint(conn)
        bad = differences(before, after)
        if bad:
            raise BackupError("the restored copy differs from the database: " + ", ".join(bad))
        rows, mb = sum(t["rows"] for t in before["tables"].values()), os.path.getsize(path) / 1e6
        print(f"restore test passed: {len(before['tables'])} tables, {rows} rows, all identical; copy is {mb:.1f} MB")
        if dry_run:
            print("dry run: copy not stored")
            return
        manifest = path.removesuffix(".dump") + ".json"
        with open(manifest, "w") as f:
            json.dump({"taken_at": now.isoformat(), "file": os.path.basename(path), "sha256": sha256(path), **before}, f, indent=1)
        tag = upload(repo, token, now, [path, manifest])
    with psycopg.connect(source, autocommit=True) as conn:   # read by collector/report.py
        conn.execute("insert into pipeline_events (kind, day, detail) values ('db_backup', %s, %s)",
                     (now.date(), Jsonb({"file": os.path.basename(path), "release": tag, "mb": round(mb, 1),
                                         "tables": len(before["tables"]), "rows": rows})))
    print(f"stored in the private repo, release {tag}")


def failed(reason: str, record: bool) -> int:
    """A missed copy goes to the weekly report through pipeline_events; nobody is emailed about a red run."""
    print(f"::error::Backup: {reason}")
    if record:
        try:
            with psycopg.connect(db.dsn(), autocommit=True) as conn:
                conn.execute("insert into pipeline_events (kind, day, detail) values "
                             "('db_backup_failed', (now() at time zone 'utc')::date, %s)", (Jsonb({"reason": reason}),))
        except (psycopg.Error, SystemExit):   # database unreachable: the report still shows the last copy's age
            print("::warning::Backup: the failure could not be recorded")
    return 1


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run").add_argument("--dry-run", action="store_true")
    sub.add_parser("restore").add_argument("file")
    args = ap.parse_args()
    record = args.cmd == "run" and not args.dry_run
    try:
        if args.cmd == "run":
            run(args.dry_run)
        else:
            restore(os.environ["RESTORE_DSN"], os.path.abspath(args.file))
            print("restored")
    except BackupError as e:
        return failed(str(e), record)
    except psycopg.Error as e:   # the message can quote data or hosts
        return failed(f"database error {e.__class__.__name__} ({e.sqlstate})", record)
    except requests.RequestException as e:
        return failed(f"network error {e.__class__.__name__}", record)
    return 0


if __name__ == "__main__":
    sys.exit(main())
