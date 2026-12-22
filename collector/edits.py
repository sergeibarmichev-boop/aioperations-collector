"""What counts as an employer's edit to a posting. Used by the main dataset and the nearby titles."""
from __future__ import annotations


def norm(v):
    """Comparable string form: 120000, 120000.0 and Decimal('120000') are the same value."""
    if v is None or v == "":
        return None
    try:
        return f"{float(v):g}"
    except (TypeError, ValueError):
        return str(v).strip()


def is_edit(field: str, old, new, same_text: bool, salary_source: str | None) -> bool:
    """Did the employer change this field, or did our reading of it change? Only employer edits go to job_versions."""
    o, n = norm(old), norm(new)
    if o == n or n is None:                    # a field the feed stopped sending is not an edit
        return False
    if same_text and field == "remote" and o is None:
        return False                           # first time we could tell the arrangement
    if same_text and field.startswith("salary_") and salary_source == "parsed":
        return False                           # same posting text, read by a newer parser
    return True
