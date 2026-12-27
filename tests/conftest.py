"""A small invented data folder. Each group of patients would be miscounted by one specific mistake."""

import csv
from pathlib import Path

import pytest

from pulseberry import pipeline
from pulseberry.guard import Guard
from pulseberry.ingest import REQUIRED_COLUMNS

KEY = b"test-key-only-for-tests-not-secret"
METFORMIN = "24 HR Metformin hydrochloride 500 MG Extended Release Oral Tablet"

# group: (patients, birth date, has diabetes, HbA1c value, HbA1c date)
GROUPS = {
    "counted": (15, "1960-05-05", True, "7.2", "2012-01-01"),
    "sameday": (4, "1960-05-05", True, "8.0", "2010-06-01"),
    "boundary": (3, "1960-05-05", True, "5.7", "2012-01-01"),
    "minor": (3, "1992-06-02", True, "8.0", "2012-01-01"),  # turns 18 the day after starting
    "birthday": (2, "1992-06-01", True, "8.0", "2012-01-01"),  # turns 18 the day of starting
    "nodiabetes": (11, "1960-05-05", False, "8.0", "2012-01-01"),
    "earlier": (3, "1960-05-05", True, "8.0", "2009-01-01"),
}
EXPECTED_ANSWER = 15 + 2


def write_folder(folder: Path, tables: dict[str, list[dict]]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    for table, columns in REQUIRED_COLUMNS.items():
        with (folder / f"{table}.csv").open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, columns, restval="", lineterminator="\n")
            writer.writeheader()
            writer.writerows(tables[table])
    return folder


def make_tables() -> dict[str, list[dict]]:
    tables = {name: [] for name in REQUIRED_COLUMNS}
    for group, (size, birth, diabetic, value, tested) in GROUPS.items():
        for number in range(size):
            pid = f"{group}-{number:04}-raw-id"
            tables["patients"].append({
                "ID": pid, "BIRTHDATE": birth, "SSN": f"999-{len(tables['patients']):02}-0001",
                "DRIVERS": f"S{len(tables['patients']):08}", "FIRST": f"Ada{number}00", "LAST": f"{group}77",
                "ADDRESS": f"{number} {group} Street", "GENDER": "F", "RACE": "white", "ETHNICITY": "nonhispanic",
            })  # fmt: skip
            if diabetic:
                tables["conditions"].append(
                    {"START": "2015-01-01", "PATIENT": pid, "ENCOUNTER": f"enc-{pid}", "CODE": "44054006",
                     "DESCRIPTION": "Diabetes"})  # fmt: skip
            for start in ("2011-03-01T10:00:00Z", "2010-06-01T23:30:00Z"):  # earliest is not first
                tables["medications"].append(
                    {"START": start, "STOP": "", "PATIENT": pid, "ENCOUNTER": f"enc-{pid}", "PAYER": "payer-one",
                     "CODE": "860975", "DESCRIPTION": METFORMIN})  # fmt: skip
            tables["observations"].append(lab(pid, value=value, date=f"{tested}T23:45:00Z"))
    return tables


def lab(pid: str, code="4548-4", value="7.2", unit="%", date="2012-01-01T08:00:00Z", kind="numeric") -> dict:
    return {"DATE": date, "PATIENT": pid, "ENCOUNTER": f"enc-{pid}", "CODE": code, "DESCRIPTION": f"test {code}",
            "VALUE": value, "UNITS": unit, "TYPE": kind}  # fmt: skip


@pytest.fixture
def tables():
    return make_tables()


@pytest.fixture
def build(tmp_path):
    """Writes the tables, runs the pipeline and returns (report, output folder)."""

    def _build(tables, name="out", key=KEY, **options):
        data = write_folder(tmp_path / f"data-{name}", tables)
        return pipeline.run(data, tmp_path / name, key, **options), tmp_path / name

    return _build


@pytest.fixture
def open_guard():
    guards = []

    def _open(out: Path) -> Guard:
        guards.append(Guard(out / pipeline.DATABASE, out / pipeline.HISTORY))
        return guards[-1]

    yield _open
    for guard in guards:
        guard.close()
