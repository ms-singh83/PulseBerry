"""The question language: a small, checked description of a group of patients.

Researchers never send SQL. They describe a group, every value is validated, and values reach the
database only as parameters.
"""

from typing import Annotated, Literal

import duckdb
from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, StringConstraints, model_validator

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Number = Annotated[FiniteFloat, Field(strict=True)]

_OPERATORS = {">": ">", ">=": ">=", "<": "<", "<=": "<=", "=": "="}
_TIMING = {
    "before": "e.day < i.day",
    "on_or_before": "e.day <= i.day",
    "same_day": "e.day = i.day",
    "on_or_after": "e.day >= i.day",
    "after": "e.day > i.day",
}


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Event(_Strict):
    """A diagnosis, drug or lab result. For a drug, `name` is any generic ingredient."""

    kind: Literal["diagnosis", "drug", "lab"]
    code: Text | None = None
    name: Text | None = None
    op: Literal[">", ">=", "<", "<=", "="] | None = None
    value: Number | Text | None = None

    @model_validator(mode="after")
    def _check(self):
        if (self.code is None) == (self.name is None):
            raise ValueError("give either code or name")
        if (self.op is None) != (self.value is None):
            raise ValueError("op and value go together")
        if self.op and self.kind != "lab":
            raise ValueError("only a lab can have op and value")
        if isinstance(self.value, str) and self.op != "=":
            raise ValueError("a text result can only be compared with =")
        return self


class Criterion(Event):
    """Something the patient must have, or with `exclude`, must not have."""

    when: Literal["any", "before", "on_or_before", "same_day", "on_or_after", "after"] = "any"
    exclude: bool = False


class Cohort(_Strict):
    """A group of patients. `index` is a first event, such as starting a drug, that ages and timing use."""

    index: Event | None = None
    min_age: int | None = Field(None, ge=0, le=90)
    max_age: int | None = Field(None, ge=0, le=89)
    sex: Literal["F", "M"] | None = None
    criteria: tuple[Criterion, ...] = Field((), max_length=8)

    @model_validator(mode="after")
    def _check(self):
        if self.index is None:
            if self.min_age is not None or self.max_age is not None:
                raise ValueError("an age needs an index event to be measured at")
            if any(item.when != "any" for item in self.criteria):
                raise ValueError("before and after need an index event")
            if not self.criteria:
                raise ValueError("give an index event or at least one criterion")
        return self


RESEARCH_QUESTION = Cohort(
    index=Event(kind="drug", name="metformin"),
    min_age=18,
    criteria=(
        Criterion(kind="diagnosis", code="44054006"),
        Criterion(kind="lab", code="4548-4", op=">", value=5.7, when="after"),
    ),
)
# The same question one filter at a time, to show how the group narrows.
RESEARCH_STEPS = (
    ("Started metformin", Cohort(index=RESEARCH_QUESTION.index)),
    ("Aged 18 or over at the start", Cohort(index=RESEARCH_QUESTION.index, min_age=18)),
    (
        "Has type 2 diabetes",
        Cohort(index=RESEARCH_QUESTION.index, min_age=18, criteria=RESEARCH_QUESTION.criteria[:1]),
    ),
    ("HbA1c above 5.7% on a later day", RESEARCH_QUESTION),
)


def _event_sql(event: Event) -> tuple[str, list]:
    """SQL giving (patient_id, day, age_years) for each matching record."""
    table, day = {
        "diagnosis": ("conditions", "start_date"),
        "drug": ("medications", "start_date"),
        "lab": ("observations", "date"),
    }[event.kind]
    if event.code is not None:
        where, values = ["code = ?"], [event.code]
    elif event.kind == "drug":
        where, values = ["list_contains(string_split(generic_name, ' / '), lower(?))"], [event.name]
    else:
        where, values = ["lower(name) = lower(?)"], [event.name]
    if event.op:
        column = "text_value" if isinstance(event.value, str) else "value"
        where.append(f"{column} {_OPERATORS[event.op]} ?")
        values.append(event.value)
    return f"SELECT patient_id, {day} AS day, age_years FROM {table} WHERE {' AND '.join(where)}", values


def find_patients(con: duckdb.DuckDBPyConnection, cohort: Cohort) -> frozenset[str]:
    """The made-up IDs in the group. For internal use only: callers outside get a guarded count."""
    where, values, with_clause = ["true"], [], ""
    source = "patients p"
    if cohort.index:
        index_sql, values = _event_sql(cohort.index)
        with_clause = f"""WITH idx AS (
            SELECT patient_id, min(day) AS day, arg_min(age_years, day) AS age FROM ({index_sql}) GROUP BY patient_id)"""
        source += " JOIN idx i USING (patient_id)"
    if cohort.min_age is not None:
        where.append("i.age >= ?")
        values.append(cohort.min_age)
    if cohort.max_age is not None:
        where.append("i.age <= ?")
        values.append(cohort.max_age)
    if cohort.sex:
        where.append("p.sex = ?")
        values.append(cohort.sex)
    for item in cohort.criteria:
        event_sql, event_values = _event_sql(item)
        timing = "" if item.when == "any" else f"AND {_TIMING[item.when]}"
        where.append(f"""{"NOT" if item.exclude else ""} EXISTS (
            SELECT 1 FROM ({event_sql}) e WHERE e.patient_id = p.patient_id {timing})""")
        values += event_values
    rows = con.execute(f"{with_clause} SELECT p.patient_id FROM {source} WHERE {' AND '.join(where)}", values)
    return frozenset(row[0] for row in rows.fetchall())
