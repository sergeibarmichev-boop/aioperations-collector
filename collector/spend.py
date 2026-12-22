"""This month's Claude spend across every job that uses the classifier budget (one monthly cap,
CLASSIFIER_MONTHLY_CAP_USD): nightly job classification, employer profiles, requirements extraction."""
from __future__ import annotations

EXTRA = (("company_profiles", "classified_at"), ("job_requirements", "extracted_at"))


def month_spend(conn) -> float:
    total = float(conn.execute("""select coalesce(sum((notes->'tokens'->>'cost_usd')::numeric), 0) from collector_runs
                                  where started_at >= date_trunc('month', now())""").fetchone()[0])
    for table, col in EXTRA:
        if conn.execute("select to_regclass(%s) is not null", (f"public.{table}",)).fetchone()[0]:
            total += float(conn.execute(f"select coalesce(sum(cost_usd), 0) from {table} "
                                        f"where {col} >= date_trunc('month', now())").fetchone()[0])
    return total
