"""The query API and web page. Every number that leaves goes through the guard."""

import json
from importlib.resources import files
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse

from pulseberry.cohort import RESEARCH_QUESTION, RESEARCH_STEPS, Cohort
from pulseberry.guard import Guard
from pulseberry.pipeline import DATABASE, HISTORY, REPORT
from pulseberry.privacy import SMALLEST_GROUP


def create_app(out: Path) -> FastAPI:
    guard = Guard(out / DATABASE, out / HISTORY)
    report = json.loads((out / REPORT).read_text(encoding="utf-8"))
    page = (files("pulseberry") / "static/index.html").read_text(encoding="utf-8")
    app = FastAPI(title="PulseBerry", description="Counts of patients, never records.")

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    def home() -> str:
        return page

    @app.post("/api/count")
    def count(cohort: Cohort) -> dict:
        """How many patients match, or a refusal."""
        return guard.ask(cohort).as_dict()

    @app.get("/api/research-question")
    def research_question() -> dict:
        """The hackathon question, and the group narrowing one filter at a time."""
        answer = guard.ask(RESEARCH_QUESTION).as_dict()
        steps = [{"label": label, **guard.ask(cohort).as_dict()} for label, cohort in RESEARCH_STEPS]
        return {
            "answer": answer,
            "steps": steps,
            "query": RESEARCH_QUESTION.model_dump(exclude_defaults=True),
        }

    @app.get("/api/catalog")
    def catalog() -> dict:
        """The diagnoses, drugs and labs held by at least 10 patients."""
        return guard.catalog()

    @app.get("/api/quality")
    def quality() -> dict:
        """What cleaning did, with small numbers of rows blurred."""
        rules = [
            {**rule, "rows": {file: _blur(count) for file, count in rule["rows"].items()}}
            for rule in report["rules"]
        ]
        file_rows = [
            {name: value if name == "file" else _blur(value) for name, value in row.items()}
            for row in report["files"]
        ]
        return {"files": file_rows, "rules": rules, "dates_shifted": report["dates_shifted"]}

    return app


def _blur(count: int) -> int | str:
    return f"under {SMALLEST_GROUP}" if 0 < count < SMALLEST_GROUP else count
