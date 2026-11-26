"""Immutable, hash-chained journal (SQLite). Every material decision,
recommendation, alert, paper trade and outcome is an append-only event.
Updates and deletes are blocked by database triggers, and the hash chain
makes any tampering with the file detectable via `verify_chain()`."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations"
GENESIS = "0" * 64


def _canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


class Journal:
    def __init__(self, path: str | Path = ":memory:"):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.migrate()

    def migrate(self):
        self.db.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
        done = {r[0] for r in self.db.execute("SELECT version FROM schema_version")}
        for f in sorted(MIGRATIONS.glob("*.sql")):
            v = int(f.name.split("_")[0])
            if v in done:
                continue
            self.db.executescript(f.read_text())
            self.db.execute("INSERT INTO schema_version VALUES (?, ?)", (v, datetime.now(timezone.utc).isoformat()))
        self.db.commit()

    def _last_hash(self) -> str:
        r = self.db.execute("SELECT hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
        return r["hash"] if r else GENESIS

    def append(self, kind: str, payload: dict, ref: str | None = None, ts: datetime | None = None) -> str:
        ts_s = (ts or datetime.now(timezone.utc)).isoformat()
        body = _canonical(payload)
        prev = self._last_hash()
        h = hashlib.sha256(f"{prev}|{ts_s}|{kind}|{ref}|{body}".encode()).hexdigest()
        self.db.execute("INSERT INTO events (ts, kind, ref, payload, prev_hash, hash) VALUES (?,?,?,?,?,?)",
                        (ts_s, kind, ref, body, prev, h))
        self.db.commit()
        return h

    def events(self, kind: str | None = None, ref: str | None = None) -> list[dict]:
        q, args = "SELECT * FROM events WHERE 1=1", []
        if kind:
            q += " AND kind = ?"
            args.append(kind)
        if ref:
            q += " AND ref = ?"
            args.append(ref)
        q += " ORDER BY seq"
        return [{"seq": r["seq"], "ts": r["ts"], "kind": r["kind"], "ref": r["ref"], "payload": json.loads(r["payload"]),
                 "hash": r["hash"]} for r in self.db.execute(q, args)]

    def verify_chain(self) -> tuple[bool, str]:
        prev = GENESIS
        for r in self.db.execute("SELECT * FROM events ORDER BY seq"):
            if r["prev_hash"] != prev:
                return False, f"chain broken at seq {r['seq']}"
            h = hashlib.sha256(f"{prev}|{r['ts']}|{r['kind']}|{r['ref']}|{r['payload']}".encode()).hexdigest()
            if h != r["hash"]:
                return False, f"record {r['seq']} was altered"
            prev = h
        return True, "ok"
