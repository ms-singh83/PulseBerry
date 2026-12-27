"""Loads the four CSV files as plain text, without judging their contents.

Text-only loading matters: letting the reader guess types could turn a bad value into a blank
before any rule had a chance to record it.
"""

import csv
import hashlib
from datetime import date
from pathlib import Path

import duckdb

# Only the columns the pipeline depends on. Extra columns are tolerated, and since the released
# tables are built from an explicit list, an unexpected column can never reach the output.
REQUIRED_COLUMNS = {
    "patients": ["ID", "BIRTHDATE", "DEATHDATE", "SSN", "DRIVERS", "PASSPORT", "FIRST", "LAST", "MAIDEN",
                 "ADDRESS", "RACE", "ETHNICITY", "GENDER"],
    "conditions": ["START", "STOP", "PATIENT", "ENCOUNTER", "CODE", "DESCRIPTION"],
    "medications": ["START", "STOP", "PATIENT", "ENCOUNTER", "PAYER", "CODE", "DESCRIPTION", "REASONCODE",
                    "REASONDESCRIPTION"],
    "observations": ["DATE", "PATIENT", "ENCOUNTER", "CODE", "DESCRIPTION", "VALUE", "UNITS", "TYPE"],
}  # fmt: skip
TABLES = tuple(REQUIRED_COLUMNS)


class InputError(Exception):
    """The data folder cannot be processed at all. The message is safe to show."""


def quote(name: str) -> str:
    """Quotes a column name or string for SQL, for the few places that cannot take a parameter."""
    return '"' + name.replace('"', '""') + '"'


def literal(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def read_header(path: Path) -> list[str]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return [name.strip().upper() for name in next(csv.reader(handle), [])]


def check_folder(folder: Path) -> dict[str, list[str]]:
    """Returns each file's header, or explains every problem at once."""
    if not folder.is_dir():
        raise InputError(f"Data folder not found: {folder}")
    headers, problems = {}, []
    for table, required in REQUIRED_COLUMNS.items():
        path = folder / f"{table}.csv"
        if not path.is_file():
            problems.append(f"{path.name} is missing")
            continue
        headers[table] = read_header(path)
        if missing := [name for name in required if name not in headers[table]]:
            problems.append(f"{path.name} has no column {', '.join(missing)}")
        if len(set(headers[table])) != len(headers[table]):
            problems.append(f"{path.name} repeats a column name")
    if problems:
        raise InputError("; ".join(problems))
    return headers


def fingerprint(folder: Path) -> str:
    """Identifies this exact set of files, so query history is only compared within one dataset."""
    digest = hashlib.sha256()
    for table in TABLES:
        with (folder / f"{table}.csv").open("rb") as handle:
            digest.update(hashlib.file_digest(handle, "sha256").digest())
    return digest.hexdigest()[:16]


def load_raw(con: duckdb.DuckDBPyConnection, folder: Path, today: date) -> dict[str, int]:
    """Creates raw_<table> (trimmed text, blanks as NULL) and starts rejected_rows.

    Returns the number of data rows found in each file, readable or not.
    """
    headers = check_folder(folder)
    con.execute(
        "CREATE TABLE rejected_rows (file VARCHAR, source_row BIGINT, action VARCHAR, reason VARCHAR)"
    )
    con.execute("CREATE TABLE run_settings AS SELECT ?::DATE AS today", [today])
    source_rows = {}
    for table, header in headers.items():
        columns = ", ".join(f"{literal(name)}: 'VARCHAR'" for name in header)
        cleaned = ", ".join(f"nullif(trim({quote(name)}), '') AS {quote(name)}" for name in header)
        con.execute(f"""
            CREATE TABLE raw_{table} AS
            SELECT row_number() OVER () AS row_id, {cleaned}
            FROM read_csv({literal(str(folder / f"{table}.csv"))}, header = true, auto_detect = false,
                          delim = ',', quote = '"', escape = '"', columns = {{{columns}}},
                          max_line_size = 16000000, store_rejects = true,
                          rejects_table = 'bad_lines_{table}', rejects_scan = 'bad_scan_{table}')""")
        _number_source_lines(con, table)
        con.execute(f"""
            INSERT INTO rejected_rows
            SELECT DISTINCT '{table}.csv', line, 'rejected', 'malformed_row' FROM bad_lines_{table}""")
        readable = con.execute(f"SELECT count(*) FROM raw_{table}").fetchone()[0]
        malformed = con.execute(f"SELECT count(DISTINCT line) FROM bad_lines_{table}").fetchone()[0]
        source_rows[table] = readable + malformed
    return source_rows


def _number_source_lines(con: duckdb.DuckDBPyConnection, table: str) -> None:
    """Turns row_id into the line number seen in a text editor, allowing for skipped bad lines."""
    con.execute(f"UPDATE raw_{table} SET row_id = row_id + 1")  # the header is line 1
    bad_lines = con.execute(f"SELECT DISTINCT line FROM bad_lines_{table} ORDER BY line").fetchall()
    for (line,) in bad_lines:
        con.execute(f"UPDATE raw_{table} SET row_id = row_id + 1 WHERE row_id >= ?", [line])
