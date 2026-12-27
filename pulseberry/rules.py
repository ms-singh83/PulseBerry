"""Every rule the pipeline can apply to a row, in one place.

The run report and the web page both read this table, so a rule cannot be applied without
being named and explained.
"""

from typing import NamedTuple


class Rule(NamedTuple):
    action: str  # rejected | removed | changed | flagged
    why: str


RULES: dict[str, Rule] = {
    # The row is not loaded, and is listed in rejected_rows.
    "malformed_row": Rule("rejected", "The line does not have the same columns as the header."),
    "missing_patient_id": Rule("rejected", "Without a patient ID the row cannot be attached to anyone."),
    "duplicate_patient_id": Rule(
        "rejected", "Two different rows claim one ID. The first is kept, not merged."
    ),
    "unknown_patient": Rule("rejected", "The patient is not in patients.csv."),
    "missing_code": Rule("rejected", "A record with no code cannot be counted as anything."),
    "bad_date": Rule("rejected", "The date is blank, not ISO format, or not a real calendar day."),
    "future_date": Rule("rejected", "The date is later than the day of the run."),
    "before_birth": Rule("rejected", "The record is dated before the patient was born."),
    "missing_value": Rule("rejected", "An observation with a blank value has no result to use."),
    "not_a_number": Rule("rejected", "A numeric test holds something that is not a number."),
    "missing_unit": Rule("rejected", "A numeric result with no unit cannot be read safely."),
    "unknown_unit": Rule("rejected", "There is no known conversion to this test's standard unit."),
    "implausible_value": Rule(
        "rejected", "The value is impossible for the test, so its unit is probably wrong."
    ),
    "exact_repeat": Rule("removed", "Every column matches an earlier row. The first copy is kept."),
    # The row is loaded, with one field altered.
    "timestamp_to_date": Rule(
        "changed", "Timestamps become the calendar date as written, with no time zone shift."
    ),
    "blank_stop_kept": Rule("changed", "A blank stop date means still ongoing, so it stays empty."),
    "bad_stop_blanked": Rule(
        "changed", "The stop date is unreadable or before the start. Only the start is trusted."
    ),
    "bad_birth_blanked": Rule(
        "changed", "Unusable birth date. The patient stays but never matches an age filter."
    ),
    "bad_death_blanked": Rule("changed", "Unusable death date, or one before birth."),
    "unit_spelling": Rule("changed", "Same unit written another way. The value is untouched."),
    "unit_label_fixed": Rule(
        "changed", "The label contradicts the size of the value, so the value is trusted."
    ),
    "unit_converted": Rule("changed", "Converted to the test's standard unit."),
    "drug_made_generic": Rule("changed", "Brand, strength, salt and form removed to leave the generic name."),
    "media_removed": Rule("changed", "ECG traces and images hidden in the value column. The test is kept."),
    "rare_text_masked": Rule(
        "changed", "A text result shared by fewer than 10 patients could identify someone."
    ),
    # The row is loaded unaltered.
    "after_death": Rule("flagged", "Dated after death. Usually the death certificate, so kept and marked."),
}
