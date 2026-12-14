"""Audit log: one SQLite row per authority decision.

SQLite needs no server and ships with Python. The default database file is
`audit.db` in the working directory; `*.db` is git-ignored. Tests use
":memory:".
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS decisions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    ts              TEXT NOT NULL,
    request_id      TEXT,
    speaker         TEXT,
    agent           TEXT,
    tool            TEXT NOT NULL,
    args_json       TEXT NOT NULL,
    category        TEXT,
    decision        TEXT NOT NULL,
    outcome         TEXT NOT NULL,
    reasons_json    TEXT NOT NULL,
    drift_json      TEXT,
    in_grant        INTEGER,
    question        TEXT,
    answer          INTEGER,
    verify_ok       INTEGER,
    verify_message  TEXT,
    latency_ms      REAL
)
"""


@dataclass(frozen=True)
class AuditRecord:
    """One decision, as written to the log."""

    tool: str
    args: dict[str, Any]
    decision: str
    outcome: str
    reasons: tuple[str, ...] = ()
    request_id: str | None = None
    speaker: str | None = None
    agent: str | None = None
    category: str | None = None
    drift: dict[str, Any] | None = None
    in_grant: bool | None = None
    question: str | None = None
    answer: bool | None = None
    verify_ok: bool | None = None
    verify_message: str | None = None
    latency_ms: float | None = None
    ts: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class AuditLog:
    """Append-only decision log backed by SQLite."""

    def __init__(self, path: str = "audit.db") -> None:
        self._conn = sqlite3.connect(path)
        self._conn.execute(SCHEMA)
        self._conn.commit()

    def record(self, rec: AuditRecord) -> None:
        """Insert one row."""
        row = asdict(rec)
        row["args_json"] = json.dumps(row.pop("args"), sort_keys=True, default=str)
        row["reasons_json"] = json.dumps(list(row.pop("reasons")))
        drift = row.pop("drift")
        row["drift_json"] = json.dumps(drift) if drift is not None else None
        cols = ", ".join(row)
        marks = ", ".join(f":{c}" for c in row)
        self._conn.execute(f"INSERT INTO decisions ({cols}) VALUES ({marks})", row)
        self._conn.commit()

    def rows(self) -> list[dict[str, Any]]:
        """All rows, oldest first, with JSON columns decoded."""
        cur = self._conn.execute("SELECT * FROM decisions ORDER BY id")
        names = [d[0] for d in cur.description]
        out = []
        for values in cur.fetchall():
            row = dict(zip(names, values))
            row["args"] = json.loads(row.pop("args_json"))
            row["reasons"] = json.loads(row.pop("reasons_json"))
            drift = row.pop("drift_json")
            row["drift"] = json.loads(drift) if drift else None
            out.append(row)
        return out

    def close(self) -> None:
        self._conn.close()
