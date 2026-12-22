"""Database connection string. Prefer DATABASE_URL; otherwise build it from the Supabase
password secret, so only the password has to be stored as a secret."""
import os
from urllib.parse import quote

# Project ref and session-pooler host come from the repository's Actions variables
# (SUPABASE_REF, SUPABASE_POOLER_HOST), so this public repo names no database.
SUPABASE_REF = os.environ.get("SUPABASE_REF", "")
POOLER_HOST = os.environ.get("SUPABASE_POOLER_HOST", "")


def dsn() -> str:
    url = os.environ.get("DATABASE_URL")
    if url:
        return url
    pw = os.environ.get("SUPABASE_DB_PASSWORD")
    if not pw:
        raise SystemExit("Set DATABASE_URL or SUPABASE_DB_PASSWORD")
    if not (SUPABASE_REF and POOLER_HOST):
        raise SystemExit("Set the SUPABASE_REF and SUPABASE_POOLER_HOST variables")
    return f"postgresql://postgres.{SUPABASE_REF}:{quote(pw, safe='')}@{POOLER_HOST}:5432/postgres?sslmode=require"
