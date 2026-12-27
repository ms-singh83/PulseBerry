"""The only way out of the dataset: a count, or a refusal.

Refusing small counts is not enough. Two allowed counts can be subtracted: if 104 people match one
question and 100 match a slightly narrower one, the 4 in between are exposed. So the guard remembers
what it has answered and refuses a question whose group differs from an earlier one by 1 to 9 people.
"""

import sqlite3
import threading
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import NamedTuple

import duckdb

from pulseberry.cohort import Cohort, find_patients
from pulseberry.privacy import SMALLEST_GROUP

REFUSAL = f"Withheld: this could describe fewer than {SMALLEST_GROUP} people, alone or combined with earlier answers."


class Answer(NamedTuple):
    count: int | None  # None when withheld

    def as_dict(self) -> dict:
        if self.count is None:
            return {"status": "withheld", "message": REFUSAL}
        return {"status": "answered", "count": self.count}


def refusal_reason(group: frozenset[str], earlier: list[frozenset[str]]) -> str | None:
    """'too_small', 'too_close' or None. For the data owner's log, never for the researcher."""
    if len(group) < SMALLEST_GROUP:
        return "too_small"
    for other in earlier:
        nested = group <= other or other <= group
        if nested and 0 < abs(len(group) - len(other)) < SMALLEST_GROUP:
            return "too_close"
    return None


class Guard:
    """Answers questions about one released dataset, sharing one history between all users.

    A shared history means two people cannot pool answers that one person would be refused.
    The history file stores questions and decisions, never patients.
    """

    def __init__(self, database: Path, history: Path):
        self._con = duckdb.connect(str(database), read_only=True)
        self._dataset = self._con.execute("SELECT fingerprint FROM dataset").fetchone()[0]
        self._history = history
        self._lock = threading.Lock()
        self._last_seen = 0
        # Everyone counts as already answered, or "all but 3 patients" would reveal those 3.
        self._answered = [
            frozenset(r[0] for r in self._con.execute("SELECT patient_id FROM patients").fetchall())
        ]
        with closing(self._open_history()) as log:
            log.execute(
                "CREATE TABLE IF NOT EXISTS queries (id INTEGER PRIMARY KEY, asked_at TEXT NOT NULL, "
                "dataset TEXT NOT NULL, question TEXT NOT NULL, decision TEXT NOT NULL)"
            )

    def _open_history(self) -> sqlite3.Connection:
        return sqlite3.connect(self._history, timeout=30, isolation_level=None)

    def ask(self, cohort: Cohort) -> Answer:
        """Counts the group if that is safe, and records the decision either way."""
        with self._lock, closing(self._open_history()) as log:
            # Lock the history first, so two processes cannot each miss the other's answer.
            log.execute("BEGIN IMMEDIATE")
            self._catch_up(log)
            group = find_patients(self._con, cohort)
            reason = refusal_reason(group, self._answered)
            log.execute(
                "INSERT INTO queries (asked_at, dataset, question, decision) VALUES (?, ?, ?, ?)",
                (datetime.now(UTC).isoformat(timespec="seconds"), self._dataset,
                 cohort.model_dump_json(exclude_defaults=True), reason or "answered"),
            )  # fmt: skip
            log.execute("COMMIT")
        return Answer(None if reason else len(group))

    def size(self, cohort: Cohort) -> int:
        """The unguarded count, for the data owner's own tests. Never expose this to researchers."""
        with self._lock:
            return len(find_patients(self._con, cohort))

    def _catch_up(self, log: sqlite3.Connection) -> None:
        """Rebuilds groups for answers recorded since we last looked, possibly by another process."""
        rows = log.execute(
            "SELECT id, question FROM queries WHERE id > ? AND dataset = ? AND decision = 'answered' ORDER BY id",
            (self._last_seen, self._dataset),
        ).fetchall()
        for row_id, question in rows:
            self._last_seen = row_id
            group = find_patients(self._con, Cohort.model_validate_json(question))
            if group not in self._answered:
                self._answered.append(group)

    def catalog(self) -> dict[str, list[dict]]:
        """What can be asked about. Items held by fewer than 10 patients are left out, without counts."""
        queries = {
            "diagnosis": "SELECT code, any_value(name) AS name FROM conditions GROUP BY code",
            "drug": "SELECT NULL AS code, name FROM (SELECT DISTINCT patient_id, "
            "unnest(string_split(generic_name, ' / ')) AS name FROM medications) GROUP BY name",
            "lab": "SELECT code, any_value(name) AS name, any_value(unit) AS unit FROM observations "
            "WHERE value IS NOT NULL GROUP BY code",
        }
        result = {}
        with self._lock:
            for kind, sql in queries.items():
                cursor = self._con.execute(
                    f"{sql} HAVING count(DISTINCT patient_id) >= {SMALLEST_GROUP} ORDER BY name"
                )
                columns = [column[0] for column in cursor.description]
                result[kind] = [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]
        return result

    def close(self) -> None:
        self._con.close()
