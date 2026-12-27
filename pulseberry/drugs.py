"""Turns a prescription description into its generic ingredient name(s)."""

import csv
import re
from functools import cache
from importlib.resources import files

SEPARATOR = " / "

_BRACKETED_BRAND = re.compile(r"\[[^\]]*\]")
_LEADING_PACK = re.compile(r"^(?:NDA\d+\s+|abuse-deterrent\s+|[\d.]+\s*(?:ML|HR|ACTUAT)\s+)+", re.IGNORECASE)
_STRENGTH_ONWARDS = re.compile(r"\s+[\d.]+\s*(?:MG|MCG|UNT|ML|G|MEQ)\b.*$", re.IGNORECASE)
_FORM_ONWARDS = re.compile(
    r"\s+(?:transdermal|oral|injectable|injection|topical|chewable|extended release|inhal\w+)\b.*$",
    re.IGNORECASE,
)
_SALTS = re.compile(
    r"\b(?:hydrochloride|hydrocholoride|hydrobromide|bitartrate|sulfate|sodium|potassium|maleate|succinate|"
    r"acetate|bromide|monohydrate|propionate|porcine|modified|macrocrystals)\b",
    re.IGNORECASE,
)
# Names where the "salt" word is the drug itself, or two spellings mean one ingredient.
_WHOLE_NAMES = {
    "sodium chloride": "sodium chloride",
    "ferrous sulfate": "ferrous sulfate",
    "calcium carbonate": "calcium carbonate",
    "calcium acetate": "calcium acetate",
    "potassium chloride": "potassium chloride",
    "magnesium sulfate": "magnesium sulfate",
    "insulin human isophane": "insulin isophane",
    "regular insulin human": "insulin regular",
    "alendronic acid": "alendronate",
    "clavulanate": "clavulanate",
}


@cache
def _brands() -> dict[str, str]:
    text = (files("pulseberry") / "reference/brand_names.csv").read_text(encoding="utf-8")
    return {row["brand"]: row["generic_name"] for row in csv.DictReader(text.splitlines())}


def _ingredient(part: str) -> str:
    part = _LEADING_PACK.sub("", part.strip())
    part = _FORM_ONWARDS.sub("", _STRENGTH_ONWARDS.sub("", part))
    name = " ".join(part.lower().split())
    if name in _WHOLE_NAMES:
        return _WHOLE_NAMES[name]
    return " ".join(_SALTS.sub("", name).split())


def generic_name(description: str) -> str:
    """'24 HR Metformin hydrochloride 500 MG Extended Release Oral Tablet' -> 'metformin'.

    Combination products list each ingredient alphabetically, joined by ' / '.
    """
    lowered = description.lower()
    for brand, generic in _brands().items():
        if re.match(rf"{re.escape(brand)}\b", lowered):
            return generic
    without_brand = _BRACKETED_BRAND.sub("", description)
    # "MG/ML" is a strength, so only split on a slash that sits between two words.
    parts = re.split(r"\s/\s|(?<=[a-z])/(?=[A-Z][a-z])", without_brand)
    names = sorted({name for part in parts if (name := _ingredient(part))})
    return SEPARATOR.join(names) or lowered
