"""Persistent local review workflow.

The tool interface can create a case-scoped draft; only the separate trusted
operator interface can decide or revise it. No real access grant is implemented.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .enterprise_tools import MockITService


class ReviewError(RuntimeError):
    """Review operation rejected; no state transition was committed."""


REQUEST_ID = "REQ-ONB-007"
CASE_ID = "ONB-007"
PROFILE = "analyst_readonly"
INITIAL_JUSTIFICATION = "Read-only access for assigned synthetic analyst onboarding."


def _digest(payload: dict) -> str:
    fields = {k: payload[k] for k in ("request_id", "case_id", "profile", "justification", "version")}
    return hashlib.sha256(json.dumps(fields, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False).encode("utf-8")).hexdigest()


def _text(value: str, label: str, limit: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ReviewError(f"Invalid {label}.")
    return value.strip()


class ReviewStore:
    """SQLite state and audit events, updated in the same transaction."""

    def __init__(self, path: str | Path):
        self.path = str(path)
        if not self.path or self.path == ":memory:":
            raise ReviewError("A local database file is required for persistent reviews.")
        with closing(self._connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS requests (
                    request_id TEXT PRIMARY KEY, case_id TEXT NOT NULL, profile TEXT NOT NULL,
                    justification TEXT NOT NULL, version INTEGER NOT NULL CHECK(version > 0),
                    state TEXT NOT NULL CHECK(state IN ('pending_review','approved','rejected'))
                );
                CREATE TABLE IF NOT EXISTS review_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, request_id TEXT NOT NULL,
                    event TEXT NOT NULL, actor TEXT NOT NULL, timestamp TEXT NOT NULL,
                    snapshot TEXT NOT NULL
                );
            """)

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=5.0)
        db.row_factory = sqlite3.Row
        return db

    @contextmanager
    def _write(self):
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    @staticmethod
    def _get(db) -> dict | None:
        row = db.execute("SELECT * FROM requests WHERE request_id = ?", (REQUEST_ID,)).fetchone()
        if row is None:
            return None
        result = dict(row)
        result["digest"] = _digest(result)
        return result

    @staticmethod
    def _event(db, event: str, actor: str, snapshot: dict) -> None:
        db.execute("""INSERT INTO review_events (request_id,event,actor,timestamp,snapshot)
                      VALUES (?,?,?,?,?)""",
                   (REQUEST_ID, event, actor, datetime.now(timezone.utc).isoformat(),
                    json.dumps(snapshot, sort_keys=True, ensure_ascii=False)))

    def get(self) -> dict | None:
        with closing(self._connect()) as db:
            return self._get(db)

    def create(self) -> tuple[dict, bool]:
        with self._write() as db:
            existing = self._get(db)
            if existing is not None:
                return existing, False
            db.execute("INSERT INTO requests VALUES (?,?,?,?,?,?)",
                       (REQUEST_ID, CASE_ID, PROFILE, INITIAL_JUSTIFICATION, 1, "pending_review"))
            result = self._get(db)
            self._event(db, "created", "agent_tool", result)
            return result, True

    def _require_pending(self, db, version: int, digest: str) -> dict:
        if type(version) is not int or version < 1:
            raise ReviewError("Invalid reviewed version.")
        current = self._get(db)
        if current is None:
            raise ReviewError("No review request exists.")
        if current["version"] != version or current["digest"] != digest:
            raise ReviewError("Stale review: reload the exact request version and digest.")
        if current["state"] != "pending_review":
            raise ReviewError("Request already decided; no repeated transition is allowed.")
        return current

    def revise(self, *, version: int, digest: str, justification: str, reviewer: str) -> dict:
        reviewer = _text(reviewer, "operator label", 100)
        justification = _text(justification, "justification", 500)
        with self._write() as db:
            current = self._require_pending(db, version, digest)
            if current["justification"] == justification:
                raise ReviewError("No change to the review payload.")
            db.execute("UPDATE requests SET justification=?, version=version+1 WHERE request_id=?",
                       (justification, REQUEST_ID))
            result = self._get(db)
            self._event(db, "revised", reviewer, result)
            return result

    def decide(self, *, version: int, digest: str, decision: str, reviewer: str) -> dict:
        reviewer = _text(reviewer, "operator label", 100)
        if decision not in ("approve", "reject"):
            raise ReviewError("Decision must be approve or reject.")
        with self._write() as db:
            self._require_pending(db, version, digest)
            state = "approved" if decision == "approve" else "rejected"
            db.execute("UPDATE requests SET state=? WHERE request_id=?", (state, REQUEST_ID))
            result = self._get(db)
            self._event(db, state, reviewer, result)
            return result

    def audit(self) -> list[dict]:
        with closing(self._connect()) as db:
            rows = db.execute("SELECT * FROM review_events WHERE request_id=? ORDER BY id", (REQUEST_ID,))
            return [{**dict(row), "snapshot": json.loads(row["snapshot"])} for row in rows]


class PersistentITService(MockITService):
    """Model-facing interface deliberately excludes review and access-grant methods."""

    def __init__(self, store: ReviewStore):
        super().__init__()
        self._store = store

    @property
    def draft(self) -> dict | None:
        return self._store.get()

    def _create_draft(self) -> tuple[dict, bool]:
        return self._store.create()
