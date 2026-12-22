import pytest

from collector import backup


def _print(rows=1, h="5", views=2):
    return {"tables": {"jobs": {"rows": rows, "hash": h}}, "objects": {"views": views}}


def test_identical_copies_pass():
    assert backup.differences(_print(), _print()) == []


def test_changed_missing_and_extra_are_named():
    assert backup.differences(_print(), _print(h="6")) == ["table jobs"]
    assert backup.differences(_print(), {"tables": {}, "objects": {"views": 1}}) == ["table jobs", "views"]
    extra = _print()
    extra["tables"]["x"] = {"rows": 0, "hash": "0"}
    assert backup.differences(_print(), extra) == ["table x"]


def test_id_counters_may_run_ahead_but_not_fall_behind():
    def f(**seq):
        return {"tables": {}, "objects": {"sequences": seq}}
    assert backup.differences(f(a=5, b=None), f(a=9, b=None)) == []
    assert backup.differences(f(a=5), f(a=4)) == ["sequences"]
    assert backup.differences(f(a=5), f()) == ["sequences"]


def test_restore_list_skips_only_what_every_database_has():
    skip = ["5; 2615 2200 SCHEMA - public pg_database_owner", "2300; 826 16484 DEFAULT ACL public DEFAULT PRIVILEGES FOR TABLES postgres"]
    keep = ["220; 1259 17000 TABLE public jobs postgres", "4001; 0 0 ACL public TABLE site_feed postgres", "4000; 0 0 ACL - SCHEMA public pg_database_owner"]
    assert all(backup.SKIP_ENTRIES.match(x) for x in skip)
    assert not any(backup.SKIP_ENTRIES.match(x) for x in keep)


def test_refuses_a_public_repo(monkeypatch):
    class R:
        status_code = 200
        json = staticmethod(lambda: {"private": False})
    monkeypatch.setattr(backup.requests, "get", lambda *a, **k: R())
    with pytest.raises(backup.BackupError, match="not private"):
        backup.upload("o/r", "t", None, [])


def test_tool_errors_never_quote_rows(monkeypatch):
    class R:
        returncode, stdout = 1, ""
        stderr = ('pg_restore: from TOC entry 12; 0 17000 TABLE DATA public.subscribers postgres\n'
                  'ERROR: duplicate key DETAIL: Key (email)=(a@b.co) already exists')
    monkeypatch.setattr(backup.subprocess, "run", lambda *a, **k: R())
    with pytest.raises(backup.BackupError) as e:
        backup.tool("pg_restore", "postgresql://u:secret@h/d")
    assert "a@b.co" not in str(e.value) and "secret" not in str(e.value)
