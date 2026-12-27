"""Replaces identities, shifts dates, and proves afterwards that nothing leaked."""

import hashlib
import hmac
import os
import re
import secrets
from pathlib import Path

import duckdb

from pulseberry.ingest import TABLES

SMALLEST_GROUP = 10  # The brief: refuse counts under 10. Also used for rare text results.
MAX_SHIFT_DAYS = 365
OLDEST_AGE = 90  # Ages of 90 and over are stored as 90, since so few people reach them.
KEY_VARIABLE = "PULSEBERRY_KEY"
DEFAULT_KEY_FILE = Path.home() / ".pulseberry" / "secret.key"


class LeakError(Exception):
    """An identifying detail reached the output, so the output was not published."""


def load_key(path: Path = DEFAULT_KEY_FILE) -> bytes:
    """Uses PULSEBERRY_KEY if set, else a key file created on first use, outside the project."""
    if value := os.environ.get(KEY_VARIABLE):
        if len(value) < 32:
            raise ValueError(f"{KEY_VARIABLE} must be at least 32 characters")
        return value.encode()
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w") as handle:
            handle.write(secrets.token_hex(32))
    return path.read_bytes().strip()


class Pseudonymizer:
    """Makes stable made-up IDs with a keyed hash.

    A plain hash would not be private: anyone holding a real ID could hash it and look it up.
    """

    def __init__(self, key: bytes, shift_dates: bool = True):
        self._key = key
        self._shift_dates = shift_dates

    def _digest(self, *parts: str) -> str:
        return hmac.new(self._key, "\x1f".join(parts).encode(), hashlib.sha256).hexdigest()

    def token(self, prefix: str, value: str | None, patient: str = "") -> str | None:
        """Passing `patient` stops two people with the same address or name sharing a token."""
        if value is None:
            return None
        return f"{prefix}-{self._digest(prefix, patient, value)[:16]}"

    def shift_days(self, patient: str) -> int:
        """One fixed offset per patient: 1 to 365 days, earlier or later, never zero."""
        if not self._shift_dates:
            return 0
        number = int(self._digest("date-shift", patient), 16)
        days = 1 + (number >> 1) % MAX_SHIFT_DAYS
        return days if number & 1 else -days


def _create_tokens(con: duckdb.DuckDBPyConnection, names: Pseudonymizer) -> None:
    rows = con.execute(
        "SELECT raw_id, concat_ws(' ', FIRST, LAST, MAIDEN), ADDRESS, SSN, DRIVERS, PASSPORT FROM clean_patients"
    ).fetchall()
    columns = [
        [raw_id for raw_id, *_ in rows],
        [names.token("PT", raw_id) for raw_id, *_ in rows],
        [names.shift_days(raw_id) for raw_id, *_ in rows],
        *(
            [names.token(prefix, row[position], patient=row[0]) for row in rows]
            for position, prefix in enumerate(("NM", "AD", "SS", "DL", "PP"), start=1)
        ),
    ]
    con.execute(
        """CREATE TABLE patient_tokens AS SELECT unnest(?::VARCHAR[]) AS raw_id,
           unnest(?::VARCHAR[]) AS patient_id, unnest(?::INTEGER[]) AS shift_days, unnest(?::VARCHAR[]) AS name_id,
           unnest(?::VARCHAR[]) AS address_id, unnest(?::VARCHAR[]) AS ssn_id, unnest(?::VARCHAR[]) AS licence_id,
           unnest(?::VARCHAR[]) AS passport_id""",
        columns,
    )
    for table, column, prefix in (("encounter_tokens", "ENCOUNTER", "EN"), ("payer_tokens", "PAYER", "PY")):
        sources = [name for name in TABLES[1:] if column == "ENCOUNTER" or name == "medications"]
        union = " UNION ".join(f"SELECT DISTINCT {column} FROM clean_{name}" for name in sources)
        values = [row[0] for row in con.execute(union).fetchall() if row[0] is not None]
        con.execute(
            f"CREATE TABLE {table} AS SELECT unnest(?::VARCHAR[]) AS raw, unnest(?::VARCHAR[]) AS token",
            [values, [names.token(prefix, value) for value in values]],
        )


def release(con: duckdb.DuckDBPyConnection, names: Pseudonymizer) -> None:
    """Writes the private tables to the attached database `released`.

    Every table is sorted by made-up ID, because keeping the input order would let someone with
    the raw file match rows by position.
    """
    _create_tokens(con, names)
    con.execute("CREATE TABLE released.rejected_rows AS SELECT * FROM rejected_rows ORDER BY ALL")
    con.execute("""
        CREATE TABLE released.patients AS
        SELECT patient_id, name_id, address_id, ssn_id, licence_id, passport_id,
            birth + shift_days AS birth_date, death + shift_days AS death_date,
            GENDER AS sex, RACE AS race, ETHNICITY AS ethnicity
        FROM clean_patients JOIN patient_tokens USING (raw_id) ORDER BY patient_id""")
    # Age is worked out before shifting: moving both dates across a leap year can change it by one.
    # Not least(age, 90): DuckDB ignores NULL there, which would turn an unknown age into 90.
    shared = f"if(age > {OLDEST_AGE}, {OLDEST_AGE}, age)::UTINYINT AS age_years, after_death"
    joins = """JOIN patient_tokens t ON t.raw_id = PATIENT
               LEFT JOIN encounter_tokens e ON e.raw = ENCOUNTER"""
    con.execute(f"""
        CREATE TABLE released.conditions AS
        SELECT patient_id, e.token AS encounter_id, start_day + shift_days AS start_date,
            stop_day + shift_days AS stop_date, CODE AS code, DESCRIPTION AS name, {shared}
        FROM clean_conditions {joins} ORDER BY patient_id, start_date, code""")
    con.execute(f"""
        CREATE TABLE released.medications AS
        SELECT patient_id, e.token AS encounter_id, y.token AS payer_id, start_day + shift_days AS start_date,
            stop_day + shift_days AS stop_date, CODE AS code, generic_name, REASONCODE AS reason_code,
            REASONDESCRIPTION AS reason_name, {shared}
        FROM clean_medications {joins} LEFT JOIN payer_tokens y ON y.raw = PAYER
        ORDER BY patient_id, start_date, code""")
    con.execute(f"""
        CREATE TABLE common_text AS SELECT CODE, text_value FROM clean_observations WHERE text_value IS NOT NULL
        GROUP BY ALL HAVING count(DISTINCT PATIENT) >= {SMALLEST_GROUP}""")
    con.execute(f"""
        CREATE TABLE released.observations AS
        SELECT patient_id, e.token AS encounter_id, start_day + shift_days AS date, o.CODE AS code, name,
            clean_value AS value, clean_unit AS unit, c.text_value AS text_value, {shared}
        FROM clean_observations o {joins}
        LEFT JOIN common_text c ON c.CODE = o.CODE AND c.text_value = o.text_value
        ORDER BY patient_id, date, code""")
    con.execute("""
        INSERT INTO changes SELECT 'observations.csv', 'rare_text_masked', count(*)
        FROM clean_observations o ANTI JOIN common_text c ON c.CODE = o.CODE AND c.text_value = o.text_value
        WHERE o.text_value IS NOT NULL""")


_TOKEN = re.compile(r"[A-Z]{2}-[0-9a-f]{16}")
_WORD = re.compile(r"[\w-]+")


def _is_distinctive(value: str) -> bool:
    """Skips IDs like '7' or '1042', which would match ordinary text such as 'Stage 7' or a drug code."""
    return len(value) >= 9 if value.isdigit() else len(value) >= 4


def find_leaks(con: duckdb.DuckDBPyConnection, reports: list[str]) -> list[str]:
    """Searches every text cell of the released tables, and the reports, for the real identifiers.

    Returns where a leak is, never what it is. It searches the raw input, including rejected rows.
    """
    single, phrases = set(), set()
    for raw_id, ssn, licence, passport, address, first, last, maiden in con.execute(
        "SELECT ID, SSN, DRIVERS, PASSPORT, ADDRESS, FIRST, LAST, MAIDEN FROM raw_patients"
    ).fetchall():
        single.update(
            value.lower() for value in (raw_id, ssn, licence, passport) if value and _is_distinctive(value)
        )
        # Lone surnames such as "Long" are ordinary words, so only match those with digits alone.
        single.update(
            n.lower() for n in (first, last, maiden) if n and _is_distinctive(n) and any(map(str.isdigit, n))
        )
        phrases.update(f"{first} {name}".lower() for name in (last, maiden) if first and name)
        if address:
            phrases.add(address.lower())

    def leaks(text: str) -> bool:
        lowered = text.lower()
        words = _WORD.findall(lowered)
        if lowered in single or not single.isdisjoint(words):
            return True
        return len(words) > 1 and any(phrase in lowered for phrase in phrases)

    found = []
    for (table,) in con.execute(
        "SELECT table_name FROM duckdb_tables() WHERE database_name = 'released' ORDER BY 1"
    ).fetchall():
        for column, kind, *_ in con.execute(f"DESCRIBE released.{table}").fetchall():
            if kind != "VARCHAR":
                continue
            values = con.execute(f'SELECT DISTINCT "{column}" FROM released.{table}').fetchall()
            if any(value and not _TOKEN.fullmatch(value) and leaks(value) for (value,) in values):
                found.append(f"{table}.{column}")
    found += [
        f"report {number}" for number, text in enumerate(reports, 1) if any(map(leaks, text.splitlines()))
    ]
    return found
