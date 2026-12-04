"""SQLite store so a WAITING_FOR_HUMAN ticket survives with no process running."""
import sqlite3
from datetime import datetime

from orchestrator.state.machine import S, Ticket

SCHEMA = """CREATE TABLE IF NOT EXISTS tickets (
  jira_key TEXT PRIMARY KEY, priority TEXT, state TEXT, entered_at TEXT, reminded INTEGER,
  correlation_id TEXT, artifact_commit_sha TEXT, clarification_thread_id TEXT)"""


class Store:
    def __init__(self, path=":memory:"):
        self.db = sqlite3.connect(path)
        self.db.execute(SCHEMA)

    def put(self, t: Ticket, **extra):
        self.db.execute(
            "INSERT INTO tickets (jira_key, priority, state, entered_at, reminded) VALUES (?,?,?,?,?) "
            "ON CONFLICT(jira_key) DO UPDATE SET priority=excluded.priority, state=excluded.state, "
            "entered_at=excluded.entered_at, reminded=excluded.reminded",
            (t.key, t.priority, t.state.value, t.entered_at.isoformat(), int(t.reminded)),
        )
        for col in ("correlation_id", "artifact_commit_sha", "clarification_thread_id"):
            if col in extra:
                self.db.execute(f"UPDATE tickets SET {col}=? WHERE jira_key=?", (extra[col], t.key))
        self.db.commit()

    def get(self, key: str) -> Ticket | None:
        row = self.db.execute(
            "SELECT jira_key, priority, state, entered_at, reminded FROM tickets WHERE jira_key=?", (key,)
        ).fetchone()
        if not row:
            return None
        return Ticket(row[0], row[1], S(row[2]), datetime.fromisoformat(row[3]), bool(row[4]))
