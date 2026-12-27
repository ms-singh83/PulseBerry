"""Works out the research answer a second way, to catch mistakes the pipeline cannot see in itself.

Deliberately shares no code with the pipeline: plain Python over the raw files, no SQL, no shifting,
no made-up IDs. If both methods agree, a bug would have to exist twice in different forms.
"""

import csv
from collections.abc import Iterator
from datetime import date
from pathlib import Path


def _rows(path: Path) -> Iterator[dict]:
    csv.field_size_limit(16_000_000)
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            if None not in row and None not in row.values():  # skip lines with too many or too few fields
                yield {name.strip().upper(): value.strip() for name, value in row.items()}


def _day(text: str) -> date | None:
    try:
        return date.fromisoformat(text[:10]) if text[4:5] == "-" else None
    except ValueError:
        return None


def _hba1c_percent(value: str, unit: str) -> float | None:
    try:
        number = float(value)
    except ValueError:
        return None
    if unit == "mmol/mol":
        number = number * 0.09148 + 2.152
    elif unit != "%":
        return None
    return number if 2 <= number <= 20 else None


def research_answer(folder: Path) -> int:
    """Adults with type 2 diabetes at first metformin, with an HbA1c above 5.7% on a later day."""
    today = date.today()
    births: dict[str, date | None] = {}
    for row in _rows(folder / "patients.csv"):
        births.setdefault(row["ID"], _day(row["BIRTHDATE"]))

    first_metformin: dict[str, date] = {}
    for row in _rows(folder / "medications.csv"):
        day, birth = _day(row["START"]), births.get(row["PATIENT"])
        if "metformin" in row["DESCRIPTION"].lower() and birth and day and birth <= day <= today:
            first_metformin[row["PATIENT"]] = min(day, first_metformin.get(row["PATIENT"], day))

    diabetic = {
        row["PATIENT"]
        for row in _rows(folder / "conditions.csv")
        if row["CODE"] == "44054006"
        and (day := _day(row["START"]))
        and (birth := births.get(row["PATIENT"]))
        and birth <= day <= today
    }
    eligible = {}
    for patient, start in first_metformin.items():
        birth = births[patient]
        had_birthday = (start.month, start.day) >= (birth.month, birth.day)
        if start.year - birth.year - (not had_birthday) >= 18 and patient in diabetic:
            eligible[patient] = start

    counted = set()
    for row in _rows(folder / "observations.csv"):
        if row["CODE"] == "4548-4" and row["PATIENT"] in eligible:
            day, percent = _day(row["DATE"]), _hba1c_percent(row["VALUE"], row["UNITS"])
            if day and percent and eligible[row["PATIENT"]] < day <= today and percent > 5.7:
                counted.add(row["PATIENT"])
    return len(counted)
