"""Breaks the pipeline on purpose and shows how it responds.

Bad rows are added to a temporary copy of the data. Where possible they target a patient who is
eligible for the research question but does not meet it, so mishandling one would change the answer.
"""

import csv
import shutil
import tempfile
from pathlib import Path
from typing import NamedTuple

import duckdb
from pydantic import ValidationError

from pulseberry import ingest, pipeline
from pulseberry.cohort import RESEARCH_QUESTION, RESEARCH_STEPS, Cohort, Criterion, Event, find_patients
from pulseberry.guard import Guard
from pulseberry.ingest import TABLES
from pulseberry.privacy import SMALLEST_GROUP, Pseudonymizer

HBA1C = {"CODE": "4548-4", "DESCRIPTION": "Hemoglobin A1c/Hemoglobin.total in Blood", "TYPE": "numeric"}


class Result(NamedTuple):
    bad_input: str
    response: str
    passed: bool


class BadRow(NamedTuple):
    label: str
    table: str
    values: dict
    expected: str  # the reason that should appear in rejected_rows


def break_it(data: Path, key: bytes) -> list[Result]:
    ingest.check_folder(data)
    with tempfile.TemporaryDirectory(prefix="pulseberry-break-") as name:
        work = Path(name)
        pipeline.run(data, work / "before", key)
        with duckdb.connect(str(work / "before" / pipeline.DATABASE), read_only=True) as con:
            answer_before = find_patients(con, RESEARCH_QUESTION)
            eligible = find_patients(con, RESEARCH_STEPS[2][1])
        target = _pick_patient(data, eligible - answer_before, Pseudonymizer(key))

        copy = work / "data"
        copy.mkdir()
        for table in TABLES:
            shutil.copyfile(data / f"{table}.csv", copy / f"{table}.csv")
        results = _bad_rows(copy, work, key, target, answer_before)
        results += _bad_file(copy, work, key)
        results += _bad_queries(work)
    return results


def _pick_patient(data: Path, wanted: frozenset[str], names: Pseudonymizer) -> dict:
    """The raw row of one wanted patient. Only the key holder can go back from made-up to real."""
    with (data / "patients.csv").open(encoding="utf-8-sig", newline="") as handle:
        rows = [{k.strip().upper(): v for k, v in row.items() if k} for row in csv.DictReader(handle)]
    return next((row for row in rows if names.token("PT", row["ID"].strip()) in wanted), rows[0])


def _append(folder: Path, table: str, values: dict) -> int:
    """Adds one row in the file's own column order and line ending. Returns its line number."""
    path = folder / f"{table}.csv"
    header = ingest.read_header(path)
    content_end = path.read_bytes()[-2:]
    newline = "\r\n" if content_end == b"\r\n" else "\n"
    with path.open("a", encoding="utf-8", newline="") as handle:
        if not content_end.endswith(b"\n"):
            handle.write(newline)
        if "RAW LINE" in values:
            handle.write(values["RAW LINE"] + newline)
        else:
            csv.writer(handle, lineterminator=newline).writerow(values.get(name, "") for name in header)
    with path.open("rb") as handle:
        return sum(1 for _ in handle)


def _bad_rows(
    copy: Path, work: Path, key: bytes, target: dict, answer_before: frozenset[str]
) -> list[Result]:
    patient = target["ID"].strip()
    high = {**HBA1C, "PATIENT": patient, "DATE": "2021-07-01T09:00:00Z", "VALUE": "9.1", "UNITS": "%"}
    metformin = {
        "PATIENT": patient,
        "CODE": "860975",
        "DESCRIPTION": "Metformin hydrochloride 500 MG Oral Tablet",
    }
    rows = [
        BadRow("A line with the wrong number of columns", "observations", {"RAW LINE": "1,2,3"}, "malformed_row"),
        BadRow("HbA1c of 48 labelled % (really mmol/mol)", "observations", {**high, "VALUE": "48"},
               "implausible_value"),
        BadRow("HbA1c in a made-up unit", "observations", {**high, "UNITS": "bananas"}, "unknown_unit"),
        BadRow("HbA1c with no unit", "observations", {**high, "UNITS": ""}, "missing_unit"),
        BadRow("HbA1c with a blank value", "observations", {**high, "VALUE": ""}, "missing_value"),
        BadRow("HbA1c that is a word", "observations", {**high, "VALUE": "high"}, "not_a_number"),
        BadRow("Test on 30 February", "observations", {**high, "DATE": "2021-02-30T09:00:00Z"}, "bad_date"),
        BadRow("Test in the year 2999", "observations", {**high, "DATE": "2999-01-01T09:00:00Z"}, "future_date"),
        BadRow("Metformin started before birth", "medications", {**metformin, "START": "1850-01-01T09:00:00Z"},
               "before_birth"),
        BadRow("Record for an unknown patient", "observations", {**high, "PATIENT": "nobody-knows-me"},
               "unknown_patient"),
        BadRow("A second person using someone's ID", "patients", {**target, "BIRTHDATE": "2015-01-01"},
               "duplicate_patient_id"),
    ]  # fmt: skip
    lines = [(row, _append(copy, row.table, row.values)) for row in rows]
    # 30 mmol/mol is a healthy 4.9%. Read as a percentage it would wrongly count this patient.
    _append(copy, "observations", {**high, "VALUE": "30", "UNITS": "mmol/mol"})
    # A clinician typing a patient's name into a result.
    secret = f"Spoke to {target['FIRST']} {target['LAST']} at {target['ADDRESS']}"
    note = {**high, "CODE": "PB-NOTE", "DESCRIPTION": "Note", "TYPE": "text", "UNITS": "", "VALUE": secret}
    _append(copy, "observations", note)

    pipeline.run(copy, work / "after", key)
    results = []
    with duckdb.connect(str(work / "after" / pipeline.DATABASE), read_only=True) as con:
        for row, line in lines:
            found = con.execute(
                "SELECT reason FROM rejected_rows WHERE file = ? AND source_row = ?",
                [f"{row.table}.csv", line],
            ).fetchone()
            reason = found[0] if found else "loaded"
            results.append(Result(row.label, f"rejected: {reason}", reason == row.expected))
        token = Pseudonymizer(key).token("PT", patient)
        converted = con.execute(
            "SELECT count(*) FROM observations WHERE patient_id = ? AND code = '4548-4' AND value = 4.8964 "
            "AND unit = '%'",
            [token],
        ).fetchone()[0]
        results.append(Result("HbA1c of 30 mmol/mol", "converted to 4.9%, not read as 30%", converted == 1))
        kept = con.execute("SELECT text_value FROM observations WHERE code = 'PB-NOTE'").fetchone()
        results.append(
            Result("Patient's name and address typed into a result", "text masked", kept == (None,))
        )
        same = find_patients(con, RESEARCH_QUESTION) == answer_before
        results.append(Result("All of the above together", "research answer unchanged", same))
    return results


def _bad_file(copy: Path, work: Path, key: bytes) -> list[Result]:
    path = copy / "conditions.csv"
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("CODE", "KODE", 1), encoding="utf-8")
    out = work / "never"
    try:
        pipeline.run(copy, out, key)
    except ingest.InputError as error:
        return [Result("File with a missing column", f"run stopped: {error}", not out.exists())]
    return [Result("File with a missing column", "run continued", False)]


def _bad_queries(work: Path) -> list[Result]:
    guard = Guard(work / "before" / pipeline.DATABASE, work / "history.sqlite")

    def withheld(cohort: Cohort) -> bool:
        return guard.ask(cohort).count is None

    results = []
    rare = Cohort(criteria=(Criterion(kind="lab", code="4548-4", op=">", value=19.9),))
    results.append(Result("Query built to match almost nobody", "withheld", withheld(rare)))
    attack = Cohort(index=Event(kind="drug", name="x' OR '1'='1"))
    results.append(
        Result("SQL injection as a drug name", "treated as plain text, withheld", withheld(attack))
    )

    guard.ask(RESEARCH_QUESTION)
    diabetes, lab = RESEARCH_QUESTION.criteria
    wider = RESEARCH_QUESTION.model_copy(
        update={"criteria": (diabetes, lab.model_copy(update={"when": "on_or_after"}))}
    )
    gap = guard.size(wider) - guard.size(RESEARCH_QUESTION)
    if guard.size(RESEARCH_QUESTION) >= SMALLEST_GROUP and 0 < gap < SMALLEST_GROUP:  # depends on the data
        results.append(
            Result("Two allowed counts that differ by a few people", "second one withheld", withheld(wider))
        )
    guard.close()
    try:
        Cohort.model_validate({"patient_id": "PT-0000000000000000"})
        results.append(Result("Query for one patient ID", "accepted", False))
    except ValidationError:
        results.append(Result("Query for one patient ID", "refused: no such field", True))
    return results
