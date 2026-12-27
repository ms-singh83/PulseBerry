"""Command line: run, ask, serve, verify, break-it."""

import argparse
import sys
from pathlib import Path

import duckdb
from pydantic import ValidationError

from pulseberry import pipeline
from pulseberry.breakit import break_it
from pulseberry.cohort import RESEARCH_QUESTION, RESEARCH_STEPS, Cohort
from pulseberry.guard import Answer, Guard
from pulseberry.ingest import InputError
from pulseberry.privacy import SMALLEST_GROUP, LeakError, load_key
from pulseberry.verify import research_answer


def _show(answer: Answer) -> str:
    return "withheld" if answer.count is None else f"{answer.count:,}"


def _open_guard(out: Path) -> Guard:
    if not (out / pipeline.DATABASE).is_file():
        raise InputError(f"No dataset in {out}. Run 'pulseberry run --data FOLDER' first.")
    return Guard(out / pipeline.DATABASE, out / pipeline.HISTORY)


def _run(args: argparse.Namespace) -> int:
    report = pipeline.run(args.data, args.out, load_key(), shift_dates=not args.no_date_shift)
    print(f"{'File':<18}{'Found':>11}{'Loaded':>11}{'Rejected':>11}{'Removed':>11}")
    for row in report["files"]:
        print(
            f"{row['file']:<18}{row['found']:>11,}{row['loaded']:>11,}{row['rejected']:>11,}{row['removed']:>11,}"
        )
    print("\nRules that affected rows")
    for rule in report["rules"]:
        for file, count in rule["rows"].items():
            print(f"  {rule['action']:<9}{rule['rule']:<22}{file:<18}{count:>11,}")
    print("\nChecks passed: row totals add up, IDs are unique, no identifying detail found in the output")

    guard = _open_guard(args.out)
    answer = guard.ask(RESEARCH_QUESTION)  # asked first, so no later question can block it
    print("\nResearch question")
    for label, cohort in RESEARCH_STEPS:
        print(f"  {label:<34}{_show(guard.ask(cohort)):>9}")
    print(f"\nAnswer: {_show(answer)} patients")
    print(f"Dataset and report are in {args.out}. Next: pulseberry serve")
    return 0


def _ask(args: argparse.Namespace) -> int:
    text = Path(args.query[1:]).read_text(encoding="utf-8") if args.query.startswith("@") else args.query
    print(_show(_open_guard(args.out).ask(Cohort.model_validate_json(text))))
    return 0


def _serve(args: argparse.Namespace) -> int:
    import uvicorn

    from pulseberry.api import create_app

    _open_guard(args.out).close()
    uvicorn.run(create_app(args.out), host="127.0.0.1", port=args.port, log_level="warning")
    return 0


def _verify(args: argparse.Namespace) -> int:
    guard = _open_guard(args.out)
    second = research_answer(args.data)
    agree = guard.size(RESEARCH_QUESTION) == second
    shown = second if second >= SMALLEST_GROUP else f"under {SMALLEST_GROUP}"
    print(f"Counted again from the raw files, without the pipeline: {shown}")
    print("Both methods agree" if agree else "MISMATCH: the two methods disagree")
    return 0 if agree else 1


def _break_it(args: argparse.Namespace) -> int:
    results = break_it(args.data, load_key())
    for result in results:
        print(f"  {'PASS' if result.passed else 'FAIL'}  {result.bad_input:<48}{result.response}")
    passed = sum(result.passed for result in results)
    print(f"\n{passed} of {len(results)} handled correctly. Your data folder was not changed.")
    return 0 if passed == len(results) else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pulseberry", description=__doc__)
    commands = parser.add_subparsers(required=True)

    def command(
        name: str, action, summary: str, data: bool = False, out: bool = True
    ) -> argparse.ArgumentParser:
        sub = commands.add_parser(name, help=summary, description=summary)
        sub.set_defaults(action=action)
        if data:
            sub.add_argument("--data", type=Path, required=True, help="folder holding the four CSV files")
        if out:
            sub.add_argument(
                "--out", type=Path, default=Path("output"), help="output folder (default: output)"
            )
        return sub

    command(
        "run", _run, "Build the private dataset and answer the research question.", data=True
    ).add_argument("--no-date-shift", action="store_true", help="keep real dates, to compare answers")
    command("ask", _ask, "Count patients matching a question.").add_argument(
        "query", help="a question as JSON, or @file.json"
    )
    command("serve", _serve, "Start the query API and web page.").add_argument(
        "--port", type=int, default=8000
    )
    command("verify", _verify, "Recount the research answer a second way.", data=True)
    command("break-it", _break_it, "Feed bad inputs in and show the response.", data=True, out=False)

    args = parser.parse_args(argv)
    try:
        return args.action(args)
    except ValidationError as error:
        print("Invalid question: " + "; ".join(item["msg"] for item in error.errors()), file=sys.stderr)
    except (InputError, LeakError, pipeline.CheckError, ValueError) as error:
        print(f"Stopped: {error}", file=sys.stderr)
    except duckdb.Error as error:  # its message can quote raw rows, so show only the type
        print(f"Stopped: the database reported {type(error).__name__}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
