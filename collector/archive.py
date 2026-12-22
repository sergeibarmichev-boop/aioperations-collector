"""Raw provenance archive (Dec 20 2026 work order, C8): every board payload, kept forever.

Each nightly run writes two gzip files and uploads them as assets of a monthly GitHub release
("raw-YYYY-MM") in this private repository:

  manifest-DATE[-RUN].ndjson.gz  one line per board read (or tried) tonight:
                                 {"c": company_id, "a": ats, "s": slug, "st": "ok"|"304"|"err"|"skip",
                                  "n": postings, "e": etag, "err": error, "j": [[posting_id, hash], ...]}
                                 i.e. the full list of what was on every board that night.
  postings-DATE[-RUN].ndjson.gz  every posting version not in the previous manifest, as the feed sent it:
                                 {"c": company_id, "a": ats, "id": posting_id, "h": hash, "raw": {...}}

A posting is stored once per distinct version (sha256 of its record), so a night costs only what
changed; the manifest proves what was on each board each night. Together they let any number be
recomputed from the source records. Nothing is ever deleted.

Why GitHub releases: free, no new account or key (the workflow's own token), unlimited total size
(2 GB per file). The full first night is ~0.5 GB compressed; later nights are tens of MB.
If the repository is ever made public, move the archive to a private store first.

Env: ARCHIVE=github, ARCHIVE_REPO (the private data repo), ARCHIVE_TOKEN (contents: write there). Without them it does nothing.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import tempfile
import time
from datetime import date

import requests

API = "https://api.github.com"
UPLOADS = "https://uploads.github.com"


def _hash(rec) -> str:
    return hashlib.sha256(json.dumps(rec, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()[:20]


class Archive:
    def __init__(self, day: date, run_id: int):
        # The archive lives in the PRIVATE data repo (ARCHIVE_REPO), written with ARCHIVE_TOKEN, never in
        # this public code repo. Without both it does nothing.
        self.enabled = (os.environ.get("ARCHIVE") == "github" and bool(os.environ.get("ARCHIVE_TOKEN"))
                        and bool(os.environ.get("ARCHIVE_REPO")))
        self.day, self.run_id = day, run_id
        self.status: dict = {"enabled": self.enabled}
        if not self.enabled:
            return
        self.repo = os.environ["ARCHIVE_REPO"]
        self.hdr = {"Authorization": f"Bearer {os.environ['ARCHIVE_TOKEN']}", "Accept": "application/vnd.github+json"}
        self.dir = tempfile.mkdtemp(prefix="aio-archive-")
        self.prev: dict[int, dict] = {}            # company_id -> {"j": {posting_id: hash}, "e": etag}
        try:
            self.status["previous_manifest"] = self._load_previous()
        except Exception as e:                      # no previous manifest: tonight stores everything
            self.status["previous_manifest"] = f"none ({e.__class__.__name__}: {str(e)[:120]})"
        self.mf = gzip.open(os.path.join(self.dir, "manifest.ndjson.gz"), "wt", compresslevel=6)
        self.pf = gzip.open(os.path.join(self.dir, "postings.ndjson.gz"), "wt", compresslevel=6)
        self.stored = self.boards = 0

    # ---- GitHub helpers ---------------------------------------------------------------------
    def _api(self, method, path, **kw):
        r = requests.request(method, f"{API}/repos/{self.repo}{path}", headers=self.hdr, timeout=60, **kw)
        return r

    def _release(self, tag: str, create: bool):
        r = self._api("GET", f"/releases/tags/{tag}")
        if r.status_code == 200:
            return r.json()
        if not create:
            return None
        r = self._api("POST", "/releases", json={
            "tag_name": tag, "name": f"Raw board archive {tag[4:]}", "prerelease": True,
            "body": "Nightly raw payloads of every job board read (collector/archive.py). Never deleted."})
        r.raise_for_status()
        return r.json()

    def _load_previous(self) -> str:
        y, m = self.day.year, self.day.month
        for tag in (f"raw-{y}-{m:02d}", f"raw-{y - (m == 1)}-{(m - 2) % 12 + 1:02d}"):
            rel = self._release(tag, create=False)
            if not rel:
                continue
            assets = [a for a in rel.get("assets", []) if a["name"].startswith("manifest-")]
            if not assets:
                continue
            a = max(assets, key=lambda a: a["created_at"])
            r = requests.get(a["url"], headers={**self.hdr, "Accept": "application/octet-stream"}, timeout=300)
            r.raise_for_status()
            for line in gzip.decompress(r.content).decode().splitlines():
                b = json.loads(line)
                if "j" in b:   # ok, 304, and the carried lists of failed or skipped boards
                    self.prev[b["c"]] = {"j": dict(b["j"]), "e": b.get("e")}
            return a["name"]
        return "none"

    # ---- per board --------------------------------------------------------------------------
    def board(self, cid: int, ats: str, slug: str, postings, *, not_modified=False, etag=None, error=None):
        if not self.enabled:
            return
        self.boards += 1
        rec = {"c": cid, "a": ats, "s": slug}
        if error:   # keep the last known list so the next night still compares against it
            rec.update(st="err", err=error[:200], j=list(((self.prev.get(cid) or {}).get("j") or {}).items()))
        elif not_modified:   # unchanged since last read: same postings as the previous manifest
            j = (self.prev.get(cid) or {}).get("j", {})
            rec.update(st="304", e=etag, n=len(j), j=list(j.items()))
        else:
            seen = (self.prev.get(cid) or {}).get("j", {})
            pairs = []
            for p in postings:
                h = _hash(p.full if p.full is not None else p.raw)
                pairs.append([p.ats_job_id, h])
                if seen.get(p.ats_job_id) != h:
                    self.pf.write(json.dumps({"c": cid, "a": ats, "id": p.ats_job_id, "h": h,
                                              "raw": p.full if p.full is not None else p.raw},
                                             separators=(",", ":"), default=str) + "\n")
                    self.stored += 1
            rec.update(st="ok", e=etag, n=len(pairs), j=pairs)
        self.mf.write(json.dumps(rec, separators=(",", ":")) + "\n")

    def skipped(self, cid: int, ats: str, slug: str):
        """A quiet board not due tonight: nothing was read; carry its last known list forward."""
        if not self.enabled or cid not in self.prev:
            return
        self.mf.write(json.dumps({"c": cid, "a": ats, "s": slug, "st": "skip",
                                  "j": list(self.prev[cid]["j"].items())}, separators=(",", ":")) + "\n")

    # ---- end of run -------------------------------------------------------------------------
    def close(self) -> dict:
        if not self.enabled:
            return self.status
        self.mf.close()
        self.pf.close()
        self.status.update(boards=self.boards, postings_stored=self.stored)
        try:
            rel = self._release(f"raw-{self.day:%Y-%m}", create=True)
            names = {a["name"] for a in rel.get("assets", [])}
            suffix = "" if f"manifest-{self.day}.ndjson.gz" not in names else f"-run{self.run_id}"
            # postings first: a manifest is only published once the versions it points to are stored
            for kind in ("postings", "manifest"):
                path = os.path.join(self.dir, f"{kind}.ndjson.gz")
                name = f"{kind}-{self.day}{suffix}.ndjson.gz"
                self._upload(rel, path, name)
                self.status[f"{kind}_mb"] = round(os.path.getsize(path) / 1e6, 1)
            self.status["uploaded"] = f"raw-{self.day:%Y-%m}/manifest-{self.day}{suffix}"
        except Exception as e:
            self.status["upload_error"] = f"{e.__class__.__name__}: {str(e)[:200]}"
        return self.status

    def _upload(self, rel, path, name):
        url = f"{UPLOADS}/repos/{self.repo}/releases/{rel['id']}/assets"
        for attempt in range(4):
            with open(path, "rb") as f:
                r = requests.post(url, params={"name": name}, data=f, timeout=1800,
                                  headers={**self.hdr, "Content-Type": "application/gzip"})
            if r.status_code in (200, 201):
                return
            time.sleep(10 * (attempt + 1))
        r.raise_for_status()
