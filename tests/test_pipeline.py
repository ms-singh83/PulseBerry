import duckdb
import pytest
from conftest import EXPECTED_ANSWER, KEY, lab, write_folder

from pulseberry import pipeline
from pulseberry.breakit import break_it
from pulseberry.cohort import RESEARCH_QUESTION
from pulseberry.drugs import generic_name
from pulseberry.ingest import InputError
from pulseberry.privacy import LeakError, Pseudonymizer
from pulseberry.verify import research_answer

PATIENT = "counted-0000-raw-id"


def query(out, sql, *values):
    with duckdb.connect(str(out / pipeline.DATABASE), read_only=True) as con:
        return con.execute(sql, values).fetchall()


def rows_for(report, rule):
    return sum(next(item for item in report["rules"] if item["rule"] == rule)["rows"].values())


@pytest.mark.parametrize("shift", [True, False])
def test_research_answer_with_and_without_shifting(tables, build, open_guard, shift):
    _, out = build(tables, shift_dates=shift)
    assert open_guard(out).ask(RESEARCH_QUESTION).count == EXPECTED_ANSWER


def test_answer_holds_for_any_key(tables, build, open_guard):
    """Different keys give different shifts, including across leap years and 18th birthdays."""
    for number in range(5):
        _, out = build(tables, name=f"out{number}", key=bytes([65 + number]) * 32)
        assert open_guard(out).size(RESEARCH_QUESTION) == EXPECTED_ANSWER


def test_second_method_agrees(tables, tmp_path):
    assert research_answer(write_folder(tmp_path / "data", tables)) == EXPECTED_ANSWER


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"PATIENT": ""}, "missing_patient_id"),
        ({"PATIENT": "stranger"}, "unknown_patient"),
        ({"CODE": ""}, "missing_code"),
        ({"DATE": ""}, "bad_date"),
        ({"DATE": "2021-02-30"}, "bad_date"),
        ({"DATE": "03/04/2020"}, "bad_date"),
        ({"DATE": "2999-01-01"}, "future_date"),
        ({"DATE": "1950-01-01"}, "before_birth"),
        ({"VALUE": "  "}, "missing_value"),
        ({"VALUE": "high"}, "not_a_number"),
        ({"VALUE": "nan"}, "not_a_number"),
        ({"UNITS": ""}, "missing_unit"),
        ({"UNITS": "bananas"}, "unknown_unit"),
        ({"VALUE": "48"}, "implausible_value"),
        ({"VALUE": "2.9"}, "implausible_value"),
    ],
)
def test_bad_observation_is_rejected_with_its_reason_and_line(tables, build, change, reason):
    tables["observations"].insert(0, lab(PATIENT) | change)
    report, out = build(tables)
    assert query(out, "SELECT * FROM rejected_rows") == [("observations.csv", 2, "rejected", reason)]
    assert rows_for(report, reason) == 1


def test_line_numbers_stay_right_after_malformed_lines(tables, tmp_path):
    tables["observations"].append(lab("stranger"))
    data = write_folder(tmp_path / "data", tables)
    path = data / "observations.csv"
    lines = path.read_text().splitlines()
    lines[3:3] = ["1,2,3", "1,2,3,4"]
    path.write_text("\n".join(lines) + "\n")
    report = pipeline.run(data, tmp_path / "out", KEY)
    found = query(tmp_path / "out", "SELECT source_row, reason FROM rejected_rows ORDER BY 1")
    assert found == [(4, "malformed_row"), (5, "malformed_row"), (len(lines), "unknown_patient")]
    assert report["files"][3]["found"] == len(lines) - 1


@pytest.mark.parametrize(
    ("code", "value", "unit", "expected", "expected_unit"),
    [
        ("4548-4", "48", "mmol/mol", 6.543, "%"),
        ("10834-0", "2.7", "g/L", 2.7, "g/dL"),  # wrong label
        ("10834-0", "27", "g/L", 2.7, "g/dL"),  # right label
        ("2885-2", "72", "g/dL", 7.2, "g/dL"),  # wrong label
        ("2885-2", "7.2", "g/dL", 7.2, "g/dL"),
        ("2339-0", "5", "mmol/L", 90.08, "mg/dL"),
        ("1742-6", "30", "[iU]/L", 30, "U/L"),
        ("brand-new-test", "1", "things", 1, "things"),
    ],
)
def test_units(tables, build, code, value, unit, expected, expected_unit):
    tables["observations"].append(lab(PATIENT, code=code, value=value, unit=unit, date="2013-01-01"))
    _, out = build(tables)
    found = query(out, "SELECT value, unit FROM observations WHERE code = ? ORDER BY age_years DESC", code)
    assert (pytest.approx(expected, abs=0.001), expected_unit) in found


def test_repeats_and_stop_dates(tables, build):
    tables["observations"].append(tables["observations"][0])
    tables["medications"][0]["STOP"] = "2001-01-01T00:00:00Z"
    report, out = build(tables)
    assert query(out, "SELECT action, reason FROM rejected_rows") == [("removed", "exact_repeat")]
    assert rows_for(report, "bad_stop_blanked") == 1


def test_patient_with_impossible_birth_date_is_kept_but_has_no_age(tables, build, open_guard):
    tables["patients"][0]["BIRTHDATE"] = "1960-02-31"
    report, out = build(tables)
    assert rows_for(report, "bad_birth_blanked") == 1
    assert report["files"][0]["loaded"] == len(tables["patients"])
    assert open_guard(out).size(RESEARCH_QUESTION) == EXPECTED_ANSWER - 1


def test_shift_is_the_same_across_files_and_keeps_gaps(tables, build):
    tables["patients"][0]["DEATHDATE"] = "2020-01-01"
    _, plain = build(tables, name="plain", shift_dates=False)
    _, moved = build(tables, name="moved")
    token = Pseudonymizer(KEY).token("PT", PATIENT)
    sql = """SELECT birth_date, death_date, (SELECT min(start_date) FROM conditions WHERE patient_id = $1),
        (SELECT min(start_date) FROM medications WHERE patient_id = $1),
        (SELECT min(date) FROM observations WHERE patient_id = $1) FROM patients WHERE patient_id = $1"""
    before, after = query(plain, sql, token)[0], query(moved, sql, token)[0]
    shifts = {(b - a).days for a, b in zip(before, after, strict=True)}
    assert len(shifts) == 1 and 0 < abs(shifts.pop()) <= 365


def test_made_up_ids_are_stable_and_depend_on_the_key():
    one, two = Pseudonymizer(b"a" * 32), Pseudonymizer(b"b" * 32)
    assert one.token("PT", "x") == one.token("PT", "x") != two.token("PT", "x")
    assert one.token("AD", "1 High St", "x") != one.token("AD", "1 High St", "y")


def test_no_identifier_in_any_output(tables, build):
    _, out = build(tables)
    everything = (out / pipeline.REPORT).read_text()
    for (table,) in query(out, "SELECT table_name FROM duckdb_tables()"):
        everything += str(query(out, f"SELECT * FROM {table}"))
    for patient in tables["patients"]:
        for column in ("ID", "SSN", "DRIVERS", "FIRST", "LAST", "ADDRESS"):
            assert patient[column] not in everything
    assert "enc-" not in everything and "payer-one" not in everything


def test_race_and_ethnicity_are_not_kept(tables, build):
    _, out = build(tables)
    columns = {row[0] for row in query(out, "SELECT column_name FROM duckdb_columns()")}
    assert "sex" in columns and columns.isdisjoint({"race", "ethnicity"})


def test_media_and_rare_text_are_removed(tables, build):
    tables["observations"] += [
        lab(PATIENT, code="ecg", value="iVBORw0KGgo" * 100, unit="", kind="text"),
        lab(PATIENT, code="note", value="Spoke to Ada", unit="", kind="text"),
    ]
    report, out = build(tables)
    assert rows_for(report, "media_removed") == rows_for(report, "rare_text_masked") == 1
    assert query(out, "SELECT DISTINCT text_value FROM observations WHERE code IN ('ecg', 'note')") == [
        (None,)
    ]


def test_leak_stops_the_run_and_publishes_nothing(tables, build, tmp_path):
    tables["conditions"][0]["DESCRIPTION"] = "Diabetes, see SSN 999-00-0001"
    with pytest.raises(LeakError, match="conditions.name") as error:
        build(tables)
    assert "999-00-0001" not in str(error.value)
    assert list((tmp_path / "out").iterdir()) == []


def test_missing_file_and_column_are_reported_together(tables, tmp_path):
    data = write_folder(tmp_path / "data", tables)
    (data / "patients.csv").unlink()
    path = data / "conditions.csv"
    path.write_text(path.read_text().replace("CODE", "KODE", 1))
    with pytest.raises(InputError, match="patients.csv is missing; conditions.csv has no column CODE"):
        pipeline.run(data, tmp_path / "out", KEY)


def test_empty_files_run_cleanly(build, open_guard):
    report, out = build({"patients": [], "conditions": [], "medications": [], "observations": []})
    assert all(row["found"] == 0 for row in report["files"])
    assert open_guard(out).ask(RESEARCH_QUESTION).count is None


def test_break_it_handles_everything(tables, tmp_path):
    results = break_it(write_folder(tmp_path / "data", tables), KEY)
    assert len(results) == 19
    assert [result for result in results if not result.passed] == []


@pytest.mark.parametrize(
    ("description", "expected"),
    [
        ("24 HR Metformin hydrochloride 500 MG Extended Release Oral Tablet", "metformin"),
        ("Metformin hydrochloride 500 MG / sitagliptin 50 MG Oral Tablet", "metformin / sitagliptin"),
        ("NDA020503 200 ACTUAT Albuterol 0.09 MG/ACTUAT Metered Dose Inhaler", "albuterol"),
        ("PACLitaxel 100 MG Injection", "paclitaxel"),
        ("Carbamazepine[Tegretol]", "carbamazepine"),
        ("Yaz 28 Day Pack", "drospirenone / ethinyl estradiol"),
        ("Sodium Chloride 9 MG/ML Injectable Solution", "sodium chloride"),
    ],
)
def test_generic_names(description, expected):
    assert generic_name(description) == expected
