"""Applies the cleaning rules. Reads raw_<table>, writes clean_<table>.

Each row gets the first reject reason that applies, or none. Rows with a reason go to
rejected_rows, the rest go to clean_<table>, so nothing can fall between the two.
"""

from importlib.resources import files

import duckdb

from pulseberry.drugs import generic_name
from pulseberry.ingest import literal, quote
from pulseberry.rules import RULES

LONGEST_TEXT_RESULT = 200  # Longer "values" are waveforms or images, not results.


def normalize(con: duckdb.DuckDBPyConnection) -> None:
    con.execute("CREATE TABLE changes (file VARCHAR, rule VARCHAR, row_count BIGINT)")
    _create_date_macros(con)
    _load_reference_tables(con)
    _clean_patients(con)
    _clean_conditions(con)
    _clean_medications(con)
    _clean_observations(con)


def _create_date_macros(con: duckdb.DuckDBPyConnection) -> None:
    # Takes the calendar date as written. Anything not ISO is refused: 03/04/2020 has two meanings.
    con.execute(r"""
        CREATE MACRO as_day(text) AS CASE
            WHEN regexp_full_match(text, '\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?)?')
            THEN try_cast(left(text, 10) AS DATE) END""")


def _load_reference_tables(con: duckdb.DuckDBPyConnection) -> None:
    folder = files("pulseberry") / "reference"
    con.execute(f"""
        CREATE TABLE lab_tests AS SELECT loinc, name, unit, min_plausible::DOUBLE AS min_plausible,
            max_plausible::DOUBLE AS max_plausible
        FROM read_csv({literal(str(folder / "lab_tests.csv"))}, header = true, all_varchar = true)""")
    # A '*' row is a spelling variant that applies to every test measured in its target unit.
    con.execute(f"""
        CREATE TABLE unit_conversions AS
        SELECT coalesce(lab_tests.loinc, c.loinc) AS loinc, from_unit, to_unit, min_value::DOUBLE AS min_value,
            max_value::DOUBLE AS max_value, factor::DOUBLE AS factor, "offset"::DOUBLE AS shift, rule
        FROM read_csv({literal(str(folder / "unit_conversions.csv"))}, header = true, all_varchar = true) c
        LEFT JOIN lab_tests ON c.loinc = '*' AND lab_tests.unit = c.to_unit""")


def _record_change(con: duckdb.DuckDBPyConnection, table: str, rule: str, count_sql: str) -> None:
    assert rule in RULES, rule
    con.execute(f"INSERT INTO changes SELECT '{table}.csv', '{rule}', ({count_sql})")


def _split(con: duckdb.DuckDBPyConnection, table: str) -> None:
    """Moves rows of checked_<table> with a reason to rejected_rows and keeps the rest."""
    con.execute(f"""
        INSERT INTO rejected_rows
        SELECT '{table}.csv', row_id, if(reason = 'exact_repeat', 'removed', 'rejected'), reason
        FROM checked_{table} WHERE reason IS NOT NULL""")
    con.execute(f"""
        CREATE TABLE clean_{table} AS SELECT * EXCLUDE (reason) FROM checked_{table} WHERE reason IS NULL""")
    con.execute(f"DROP TABLE checked_{table}")


def _repeat_number(con: duckdb.DuckDBPyConnection, table: str) -> str:
    """SQL for 'which copy of an identical row is this?', comparing every column in the file."""
    names = [row[0] for row in con.execute(f"DESCRIBE raw_{table}").fetchall() if row[0] != "row_id"]
    return f"row_number() OVER (PARTITION BY {', '.join(map(quote, names))} ORDER BY row_id)"


def _clean_patients(con: duckdb.DuckDBPyConnection) -> None:
    con.execute(f"""
        CREATE TABLE checked_patients AS
        WITH parsed AS (
            SELECT *, as_day(BIRTHDATE) AS birth, as_day(DEATHDATE) AS death,
                {_repeat_number(con, "patients")} AS copy,
                row_number() OVER (PARTITION BY ID ORDER BY row_id) AS id_use
            FROM raw_patients),
        dated AS (
            SELECT * REPLACE (if(birth <= today AND birth >= DATE '1880-01-01', birth, NULL) AS birth)
            FROM parsed, run_settings)
        SELECT row_id, ID AS raw_id, FIRST, LAST, MAIDEN, ADDRESS, SSN, DRIVERS, PASSPORT, GENDER, RACE, ETHNICITY,
            birth, if(death <= today AND death >= coalesce(birth, death), death, NULL) AS death,
            birth IS NULL AS bad_birth, DEATHDATE IS NOT NULL AS had_death,
            CASE WHEN ID IS NULL THEN 'missing_patient_id'
                 WHEN copy > 1 THEN 'exact_repeat'
                 WHEN id_use > 1 THEN 'duplicate_patient_id' END AS reason
        FROM dated""")
    _split(con, "patients")
    _record_change(
        con, "patients", "bad_birth_blanked", "SELECT count(*) FROM clean_patients WHERE bad_birth"
    )
    _record_change(con, "patients", "bad_death_blanked",
                   "SELECT count(*) FROM clean_patients WHERE had_death AND death IS NULL")  # fmt: skip


def _event_reasons(date_column: str) -> str:
    """The checks shared by conditions, medications and observations."""
    return f"""
        WHEN PATIENT IS NULL THEN 'missing_patient_id'
        WHEN p.raw_id IS NULL THEN 'unknown_patient'
        WHEN {date_column} IS NULL THEN 'bad_date'
        WHEN {date_column} > today THEN 'future_date'
        WHEN {date_column} < birth THEN 'before_birth'
        WHEN CODE IS NULL THEN 'missing_code'"""


def _record_event_changes(con: duckdb.DuckDBPyConnection, table: str, date_column: str) -> None:
    _record_change(con, table, "timestamp_to_date",
                   f"SELECT count(*) FROM clean_{table} WHERE length({date_column}) > 10")  # fmt: skip
    _record_change(con, table, "after_death", f"SELECT count(*) FROM clean_{table} WHERE after_death")
    if table == "observations":
        return
    _record_change(con, table, "blank_stop_kept", f"SELECT count(*) FROM clean_{table} WHERE STOP IS NULL")
    _record_change(con, table, "bad_stop_blanked",
                   f"SELECT count(*) FROM clean_{table} WHERE STOP IS NOT NULL AND stop_day IS NULL")  # fmt: skip


# Complete years, so someone turns 18 on their birthday and not before.
AGE = "date_sub('year', birth, start_day)"


def _start_stop_sql(con: duckdb.DuckDBPyConnection, table: str, extra_columns: str) -> str:
    return f"""
        CREATE TABLE checked_{table} AS
        WITH parsed AS (
            SELECT *, as_day(START) AS start_day, as_day(STOP) AS stop_parsed,
                {_repeat_number(con, table)} AS copy
            FROM raw_{table})
        SELECT parsed.row_id, PATIENT, ENCOUNTER, CODE, START, STOP, start_day, {extra_columns},
            if(stop_parsed >= start_day, stop_parsed, NULL) AS stop_day,
            {AGE} AS age, coalesce(start_day > death, false) AS after_death,
            CASE {_event_reasons("start_day")} WHEN copy > 1 THEN 'exact_repeat' END AS reason
        FROM parsed CROSS JOIN run_settings LEFT JOIN clean_patients p ON p.raw_id = PATIENT"""


def _clean_conditions(con: duckdb.DuckDBPyConnection) -> None:
    con.execute(_start_stop_sql(con, "conditions", "DESCRIPTION"))
    _split(con, "conditions")
    _record_event_changes(con, "conditions", "START")


def _clean_medications(con: duckdb.DuckDBPyConnection) -> None:
    descriptions = [
        row[0]
        for row in con.execute(
            "SELECT DISTINCT DESCRIPTION FROM raw_medications WHERE DESCRIPTION IS NOT NULL"
        ).fetchall()
    ]
    con.execute(
        "CREATE TABLE drug_names AS SELECT unnest(?::VARCHAR[]) AS DESCRIPTION, unnest(?::VARCHAR[]) AS generic_name",
        [descriptions, [generic_name(text) for text in descriptions]],
    )
    con.execute(_start_stop_sql(con, "medications", "PAYER, REASONCODE, REASONDESCRIPTION, DESCRIPTION"))
    _split(con, "medications")
    con.execute("""
        CREATE OR REPLACE TABLE clean_medications AS
        SELECT m.*, generic_name FROM clean_medications m LEFT JOIN drug_names USING (DESCRIPTION)""")
    _record_event_changes(con, "medications", "START")
    _record_change(con, "medications", "drug_made_generic",
                   "SELECT count(*) FROM clean_medications WHERE generic_name <> DESCRIPTION")  # fmt: skip


def _clean_observations(con: duckdb.DuckDBPyConnection) -> None:
    # Tests missing from our table use whichever unit is most common for them in this folder.
    con.execute("""
        CREATE TABLE test_units AS
        SELECT loinc, name, unit, min_plausible, max_plausible FROM lab_tests
        UNION ALL
        SELECT CODE, mode(DESCRIPTION), mode(UNITS), NULL, NULL FROM raw_observations
        WHERE lower(TYPE) = 'numeric' AND CODE NOT IN (SELECT loinc FROM lab_tests) GROUP BY CODE""")
    con.execute(f"""
        CREATE TABLE checked_observations AS
        WITH parsed AS (
            SELECT o.*, as_day(DATE) AS start_day, t.loinc IS NOT NULL AS is_numeric, t.name AS test_name,
                t.unit AS standard_unit, min_plausible, max_plausible,
                if(is_numeric, try_cast(VALUE AS DOUBLE), NULL) AS number,
                {_repeat_number(con, "observations")} AS copy
            FROM raw_observations o LEFT JOIN test_units t ON t.loinc = o.CODE),
        converted AS (
            SELECT parsed.*, c.rule AS unit_rule,
                if(c.rule IS NULL, number, round(number * factor + shift, 4)) AS clean_value,
                coalesce(to_unit, UNITS) AS clean_unit
            FROM parsed LEFT JOIN unit_conversions c ON c.loinc = CODE AND c.from_unit = UNITS
                AND number >= coalesce(min_value, '-infinity'::DOUBLE)
                AND number < coalesce(max_value, 'infinity'::DOUBLE))
        SELECT o.row_id, PATIENT, ENCOUNTER, CODE, DATE, start_day, is_numeric, unit_rule, clean_value, clean_unit,
            coalesce(test_name, DESCRIPTION) AS name,
            if(is_numeric OR length(VALUE) > {LONGEST_TEXT_RESULT}, NULL, VALUE) AS text_value,
            NOT is_numeric AND length(VALUE) > {LONGEST_TEXT_RESULT} AS had_media,
            {AGE} AS age, coalesce(start_day > death, false) AS after_death,
            CASE {_event_reasons("start_day")}
                 WHEN VALUE IS NULL THEN 'missing_value'
                 WHEN is_numeric AND (number IS NULL OR NOT isfinite(number)) THEN 'not_a_number'
                 WHEN is_numeric AND UNITS IS NULL AND standard_unit IS NOT NULL THEN 'missing_unit'
                 WHEN is_numeric AND clean_unit IS DISTINCT FROM standard_unit THEN 'unknown_unit'
                 WHEN is_numeric AND (clean_value < min_plausible OR clean_value > max_plausible) THEN 'implausible_value'
                 WHEN copy > 1 THEN 'exact_repeat' END AS reason
        FROM converted o CROSS JOIN run_settings LEFT JOIN clean_patients p ON p.raw_id = PATIENT""")
    _split(con, "observations")
    _record_event_changes(con, "observations", "DATE")
    for rule in ("unit_spelling", "unit_label_fixed", "unit_converted"):
        _record_change(con, "observations", rule,
                       f"SELECT count(*) FROM clean_observations WHERE unit_rule = '{rule}'")  # fmt: skip
    _record_change(
        con, "observations", "media_removed", "SELECT count(*) FROM clean_observations WHERE had_media"
    )
