import sqlite3

import pytest
from conftest import EXPECTED_ANSWER
from fastapi.testclient import TestClient
from pydantic import ValidationError

from pulseberry.api import create_app
from pulseberry.cohort import RESEARCH_QUESTION, Cohort
from pulseberry.guard import refusal_reason
from pulseberry.pipeline import HISTORY

DIABETES = {"kind": "diagnosis", "code": "44054006"}
METFORMIN = {"kind": "drug", "name": "metformin"}


def cohort(**fields) -> Cohort:
    return Cohort.model_validate(fields)


def hba1c(when, value=5.7, **extra):
    return {"kind": "lab", "code": "4548-4", "op": ">", "value": value, "when": when, **extra}


def people(*numbers):
    return frozenset(map(str, numbers))


def test_refusal_rules():
    hundred = people(*range(100))
    assert refusal_reason(people(*range(9)), []) == "too_small"
    assert refusal_reason(people(*range(10)), []) is None
    assert refusal_reason(people(*range(91)), [hundred]) == "too_close"
    assert refusal_reason(people(*range(90)), [hundred]) is None
    assert refusal_reason(hundred, [hundred]) is None  # asking again reveals nothing new
    assert refusal_reason(people(*range(5, 105)), [hundred]) is None  # overlapping, cannot be subtracted


@pytest.fixture
def guard(tables, build, open_guard):
    return open_guard(build(tables)[1])


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"criteria": [DIABETES]}, 30),
        ({"criteria": [DIABETES | {"exclude": True}]}, 11),
        ({"criteria": [{"kind": "diagnosis", "name": "diabetes"}]}, 30),
        ({"index": METFORMIN, "max_age": 17}, 3),
        ({"index": METFORMIN, "min_age": 18, "max_age": 18}, 2),
        ({"index": METFORMIN, "criteria": [hba1c("before")]}, 3),
        ({"index": METFORMIN, "criteria": [hba1c("same_day")]}, 4),
        ({"index": METFORMIN, "criteria": [hba1c("on_or_after", 7.9)]}, 20),
        ({"index": METFORMIN, "sex": "M"}, 0),
    ],
)
def test_question_language(guard, fields, expected):
    assert guard.size(cohort(**fields)) == expected


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"min_age": 18},
        {"patient_id": "PT-1"},
        {"criteria": [hba1c("after")]},
        {"criteria": [DIABETES | {"op": ">", "value": 1}]},
        {"criteria": [{"kind": "lab", "code": "x", "op": "> 0 OR 1=1 --", "value": 1}]},
        {"criteria": [{"kind": "lab", "code": "x", "op": ">", "value": "high"}]},
        {"criteria": [{"kind": "lab", "code": "x", "op": ">"}]},
        {"criteria": [{"kind": "drug", "name": "a", "code": "b"}]},
    ],
)
def test_invalid_questions(fields):
    with pytest.raises(ValidationError):
        cohort(**fields)


def test_differencing_is_refused_in_either_order(guard):
    wider = cohort(index=METFORMIN, min_age=18, criteria=[DIABETES, hba1c("on_or_after")])
    assert guard.ask(wider).count == EXPECTED_ANSWER + 4
    assert guard.ask(RESEARCH_QUESTION).count is None


def test_nearly_everyone_is_refused(guard):
    everyone_but_four = cohort(index=METFORMIN, criteria=[hba1c("same_day", exclude=True)])
    assert guard.ask(everyone_but_four).count is None


def test_history_survives_restarts_and_is_shared(tables, build, open_guard):
    _, out = build(tables)
    first, second = open_guard(out), open_guard(out)
    assert first.ask(RESEARCH_QUESTION).count == EXPECTED_ANSWER
    wider = cohort(index=METFORMIN, min_age=18, criteria=[DIABETES, hba1c("on_or_after")])
    assert second.ask(wider).count is None
    assert open_guard(out).ask(wider).count is None
    with sqlite3.connect(out / HISTORY) as log:
        assert "PT-" not in str(log.execute("SELECT * FROM queries").fetchall())


def test_api(tables, build):
    _, out = build(tables)
    client = TestClient(create_app(out))
    assert client.get("/api/research-question").json()["answer"] == {
        "status": "answered",
        "count": EXPECTED_ANSWER,
    }
    without_diabetes = {"criteria": [DIABETES | {"exclude": True}]}
    assert client.post("/api/count", json=without_diabetes).json()["count"] == 11
    small = client.post("/api/count", json={"index": METFORMIN, "max_age": 17}).json()
    zero = client.post("/api/count", json={"index": METFORMIN, "sex": "M"}).json()
    close = client.post(
        "/api/count", json={"index": METFORMIN, "criteria": [hba1c("same_day", exclude=True)]}
    ).json()
    assert small == zero == close and small["status"] == "withheld" and "count" not in small
    assert client.post("/api/count", json={"patient_id": "x"}).status_code == 422
    assert "PulseBerry" in client.get("/").text
    for path in ("/api/catalog", "/api/quality", "/api/research-question"):
        response = client.get(path)
        assert response.status_code == 200 and "PT-" not in response.text
