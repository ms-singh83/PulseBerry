"""Runs every step in order and publishes the result only if all checks pass."""

import json
import os
import shutil
import tempfile
from datetime import date
from pathlib import Path

import duckdb

from pulseberry import ingest, normalize, privacy
from pulseberry.rules import RULES

DATABASE = "pulseberry.duckdb"
REPORT = "report.json"
HISTORY = "query_history.sqlite"


class CheckError(Exception):
    """A check on the finished dataset failed, so it was not published."""


def run(data: Path, out: Path, key: bytes, shift_dates: bool = True, today: date | None = None) -> dict:
    """Builds out/pulseberry.duckdb and out/report.json from a data folder. Returns the report."""
    ingest.check_folder(data)
    out.mkdir(parents=True, exist_ok=True)
    # Raw data lives only in memory, spilling to a private folder that is deleted at the end.
    # The output is a separate new file, so no raw value can linger in its unused pages.
    with (
        tempfile.TemporaryDirectory(prefix="pulseberry-") as spill,
        tempfile.TemporaryDirectory(dir=out) as build,
    ):
        with duckdb.connect(config={"temp_directory": spill}) as con:
            report = _build(con, data, Path(build), key, shift_dates, today or date.today())
        os.replace(Path(build) / DATABASE, out / DATABASE)
        shutil.move(Path(build) / REPORT, out / REPORT)
    return report


def _build(
    con: duckdb.DuckDBPyConnection, data: Path, build: Path, key: bytes, shift: bool, today: date
) -> dict:
    con.execute(f"ATTACH {ingest.literal(str(build / DATABASE))} AS released")
    source_rows = ingest.load_raw(con, data, today)
    normalize.normalize(con)
    privacy.release(con, privacy.Pseudonymizer(key, shift))
    dataset = ingest.fingerprint(data)
    con.execute(
        "CREATE TABLE released.dataset AS SELECT ? AS fingerprint, ? AS dates_shifted", [dataset, shift]
    )

    report = {
        "dataset": dataset,
        "dates_shifted": shift,
        "files": _count_rows(con, source_rows),
        "rules": _count_rules(con),
    }
    text = json.dumps(report, indent=2)
    _check(con, report, text)
    (build / REPORT).write_text(text + "\n", encoding="utf-8")
    con.execute("DETACH released")
    return report


def _count_rows(con: duckdb.DuckDBPyConnection, source_rows: dict[str, int]) -> list[dict]:
    result = []
    for table, found in source_rows.items():
        loaded = con.execute(f"SELECT count(*) FROM released.{table}").fetchone()[0]
        rejected, removed = con.execute(
            "SELECT count(*) FILTER (action = 'rejected'), count(*) FILTER (action = 'removed') "
            "FROM released.rejected_rows WHERE file = ?",
            [f"{table}.csv"],
        ).fetchone()
        result.append(
            {
                "file": f"{table}.csv",
                "found": found,
                "loaded": loaded,
                "rejected": rejected,
                "removed": removed,
            }
        )
    return result


def _count_rules(con: duckdb.DuckDBPyConnection) -> list[dict]:
    counts = con.execute("""
        SELECT file, rule, sum(row_count)::BIGINT FROM (
            FROM changes UNION ALL SELECT file, reason, count(*) FROM rejected_rows GROUP BY ALL)
        GROUP BY ALL ORDER BY file""").fetchall()
    return [
        {
            "rule": name,
            "action": rule.action,
            "why": rule.why,
            "rows": {file: count for file, reason, count in counts if reason == name and count},
        }
        for name, rule in RULES.items()
    ]


def _check(con: duckdb.DuckDBPyConnection, report: dict, text: str) -> None:
    for row in report["files"]:
        if row["found"] != row["loaded"] + row["rejected"] + row["removed"]:
            raise CheckError(f"{row['file']}: rows found do not equal rows loaded, rejected and removed")
    if report["dates_shifted"]:
        unmoved = con.execute(
            "SELECT count(*) FROM clean_patients JOIN patient_tokens USING (raw_id) WHERE shift_days = 0"
        ).fetchone()[0]
        if unmoved:
            raise CheckError("some patients' dates were not shifted")
    tokens, patients = con.execute(
        "SELECT count(DISTINCT patient_id), count(*) FROM released.patients"
    ).fetchone()
    if tokens != patients:
        raise CheckError("two patients share a made-up ID")
    if leaks := privacy.find_leaks(con, [text]):
        raise privacy.LeakError(f"identifying detail found in {', '.join(leaks)}; nothing was published")
