"""SQLite store so a WAITING_FOR_HUMAN ticket survives with no process running."""
import json
import sqlite3
from datetime import datetime

from orchestrator.state.machine import S, Ticket

SCHEMA = """
CREATE TABLE IF NOT EXISTS tickets (
  jira_key TEXT PRIMARY KEY, priority TEXT, state TEXT, entered_at TEXT, reminded INTEGER,
  correlation_id TEXT, threads TEXT, rounds INTEGER, answered TEXT, scale TEXT, artifact_commit_sha TEXT);
CREATE TABLE IF NOT EXISTS runs (jira_key TEXT PRIMARY KEY, pid INTEGER);
CREATE TABLE IF NOT EXISTS own_posts (post_id TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS threads (thread_id TEXT PRIMARY KEY, jira_key TEXT, channel TEXT, round INTEGER);
"""
COLS = "jira_key, priority, state, entered_at, reminded, correlation_id, threads, rounds, answered, scale"


class Store:
    def __init__(self, path=":memory:"):
        self.db = sqlite3.connect(path)
        self.db.executescript(SCHEMA)

    def put(self, t: Ticket):
        self.db.execute(
            f"INSERT OR REPLACE INTO tickets ({COLS}) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (t.key, t.priority, t.state.value, t.entered_at.isoformat(), int(t.reminded),
             t.correlation_id, json.dumps(t.threads), t.rounds, json.dumps(t.answered), t.scale),
        )
        self.db.executemany("INSERT OR IGNORE INTO threads VALUES (?,?,?,?)",
                            [(th, t.key, ch, t.rounds) for ch, th in t.threads.items()])
        self.db.commit()

    def get(self, key: str) -> Ticket | None:
        row = self.db.execute(f"SELECT {COLS} FROM tickets WHERE jira_key=?", (key,)).fetchone()
        return self._ticket(row) if row else None

    def thread(self, thread_id: str) -> tuple[str, str, int] | None:
        """(jira_key, channel, round) for any thread ever opened, including earlier rounds."""
        return self.db.execute("SELECT jira_key, channel, round FROM threads WHERE thread_id=?", (thread_id,)).fetchone()

    def set_run(self, key, pid):
        self.db.execute("INSERT OR REPLACE INTO runs VALUES (?,?)", (key, pid))
        self.db.commit()

    def run_pid(self, key) -> int | None:
        row = self.db.execute("SELECT pid FROM runs WHERE jira_key=?", (key,)).fetchone()
        return row[0] if row else None

    def add_own(self, post_id):
        self.db.execute("INSERT OR IGNORE INTO own_posts VALUES (?)", (post_id,))
        self.db.commit()

    def own_ids(self) -> set:
        """Last part of every message id the pipeline posted (comment id, ts, ...)."""
        return {r[0].rsplit(":", 1)[-1] for r in self.db.execute("SELECT post_id FROM own_posts")}

    def waiting(self) -> list[Ticket]:
        rows = self.db.execute(f"SELECT {COLS} FROM tickets WHERE state=?", (S.WAITING_FOR_HUMAN.value,))
        return [self._ticket(r) for r in rows]

    @staticmethod
    def _ticket(r):
        return Ticket(r[0], r[1], S(r[2]), datetime.fromisoformat(r[3]), bool(r[4]), r[5], json.loads(r[6]), r[7], json.loads(r[8]), r[9])
