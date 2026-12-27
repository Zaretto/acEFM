"""Reference data for marked checks.

A <check> of a runscript that carries ref="<id>" is marked: it asserts a
reference figure. The reference file is a CSV with one row per id, holding the
value and limit the check must declare and the date of the source data.

The node before a marked check, white space aside, is a comment that begins
with "ref <id>:" for its id. It records where the figure comes from; nothing
reads the rest of it.
"""

import calendar
import csv
import math
import re
from datetime import date
from xml.etree import ElementTree as ET

COLUMNS = (
    "id", "test", "figure", "manual_value", "manual_unit", "check_property",
    "check_value", "check_unit", "derivation", "limit", "limit_basis",
    "data_date", "evidence", "tests", "known_deviation", "deviation_limit",
    "note",
)

# Columns that may be left empty: units of a dimensionless figure, and fields
# that apply to some rows only. A row with no figure name is its own figure.
_OPTIONAL = frozenset((
    "figure", "manual_unit", "check_unit", "tests", "known_deviation", "deviation_limit",
    "note",
))

# What a row is evidence of: a figure the model was fitted to, or one held out
# of the fit.
EVIDENCE = ("fitted", "held-out")

# Largest difference between two numbers that counts as equal.
_EQUAL = 1e-9

_DATE_RE = re.compile(r"(\d{4})-(\d{2})(?:-(\d{2}))?")


class ReferenceDataError(ValueError):
    """The reference file and the marked checks cannot be trusted."""


class Row(dict):
    """One row of the reference file: column name to text, with its line."""

    def __init__(self, values, line):
        super().__init__(values)
        self.line = line

    def __str__(self):
        return f"reference row '{self['id']}' (line {self.line})"


def _number(text):
    """Return text as a finite float, or None."""
    try:
        value = float(text)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _data_date(text):
    """Return a YYYY-MM-DD or YYYY-MM date; a month counts as its last day."""
    match = _DATE_RE.fullmatch(text)
    if not match:
        raise ValueError(f"'{text}' is not YYYY-MM-DD or YYYY-MM")
    year, month = int(match.group(1)), int(match.group(2))
    if match.group(3):
        return date(year, month, int(match.group(3)))
    first = date(year, month, 1)
    return first.replace(day=calendar.monthrange(year, month)[1])


def read_reference_csv(path):
    """Return {id: Row} for the reference file.

    Raises ReferenceDataError for a missing column, a row without an id or
    another required field, a row with more fields than the header, an evidence
    value that is not one of EVIDENCE, or an id used twice.
    """
    rows = {}
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        header = reader.fieldnames or []
        missing = [c for c in COLUMNS if c not in header]
        if missing:
            raise ReferenceDataError(
                f"{path}: missing column(s): {', '.join(missing)}")
        for record in reader:
            line = reader.line_num
            if None in record:
                raise ReferenceDataError(
                    f"{path} line {line}: more fields than the header")
            row = Row({k: (v or "").strip() for k, v in record.items()}, line)
            # Ahead of the empty-field test, so that the message names the id.
            if row["id"] and row["evidence"] not in EVIDENCE:
                raise ReferenceDataError(
                    f"{path}: {row}: evidence '{row['evidence']}' is not one "
                    f"of {', '.join(EVIDENCE)}")
            empty = [c for c in COLUMNS if c not in _OPTIONAL and not row[c]]
            if empty:
                raise ReferenceDataError(
                    f"{path} line {line}: empty field(s): {', '.join(empty)}")
            if row["id"] in rows:
                raise ReferenceDataError(
                    f"{path}: id '{row['id']}' is on line "
                    f"{rows[row['id']].line} and on line {line}")
            rows[row["id"]] = row
    return rows


def mark_check(check_elem, ref_id, source_text):
    """Attach ref_id to a check result.

    check_elem is a result element of a report, which takes a ref attribute,
    or a check result object, which takes ref and ref_source. source_text says
    which script check the id comes from. Nothing reads ref_source; an error
    message about a marked result can name the script check with it.
    """
    if isinstance(check_elem, ET.Element):
        check_elem.set("ref", ref_id)
    else:
        check_elem.ref = ref_id
        check_elem.ref_source = source_text


def verify_check_matches_row(check, row):
    """Raise ReferenceDataError unless the script check declares what row says.

    property must equal check_property; value and tol_abs must equal
    check_value and limit as numbers. A marked check takes no tol_rel, which
    would widen the limit. A unit attribute, where the check has one, must
    equal check_unit.
    """
    def differs(what, declared, expected):
        return ReferenceDataError(
            f"check ref=\"{check.get('ref')}\": {what} is {declared} in the "
            f"script and {expected} in {row}")

    if check.get("property") != row["check_property"]:
        raise differs("property", check.get("property"), row["check_property"])

    for attribute, column in (("value", "check_value"), ("tol_abs", "limit")):
        declared = _number(check.get(attribute))
        expected = _number(row[column])
        if (declared is None or expected is None
                or not abs(declared - expected) <= _EQUAL):
            raise differs(attribute, check.get(attribute) or "not set",
                          row[column])

    if check.get("tol_rel"):
        raise differs("tol_rel", check.get("tol_rel"), "not allowed")

    unit = check.get("unit")
    if unit is not None and unit != row["check_unit"]:
        raise differs("unit", unit, row["check_unit"])


def fail_on_pre_date(cutoff, rows):
    """Raise ReferenceDataError for a row dated on or after cutoff."""
    for row in rows:
        try:
            dated = _data_date(row["data_date"])
        except ValueError as exc:
            raise ReferenceDataError(f"{row}: data_date: {exc}") from None
        if dated >= cutoff:
            raise ReferenceDataError(
                f"{row}: data_date {row['data_date']} is on or after the "
                f"cut-off {cutoff.isoformat()}")


def _script_checks(script_path):
    """Yield (event name, position, <check>, note) for each check of a runscript.

    position counts the checks of the event. note is the text of the comment
    that is the node before the check, white space aside, or "" when that node
    is not a comment.
    """
    parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True,
                                                insert_pis=True))
    run = ET.parse(script_path, parser).getroot().find("run")
    if run is None:
        return
    for event in run.findall("event"):
        position, before = 0, None
        for node in event:
            if node.tag == "check":
                note = ""
                if (before is not None and before.tag is ET.Comment
                        and not (before.tail or "").strip()):
                    note = (before.text or "").strip()
                yield event.get("name") or "", position, node, note
                position += 1
            before = node


def verify_reference_data(reference_path, cutoff_text, scripts):
    """Join the marked checks of the scripts to the rows of the reference file.

    scripts is a list of (test name, script path). Returns
    {script path: {(event name, position): ref id}}.

    Raises ReferenceDataError when a row is dated on or after the cut-off, a
    marked check has no row or differs from it or is not preceded by its
    comment, an id is on two checks, a row has no check, or a row names a test
    that does not carry its check. A script that cannot be read is an error only
    when a row names its test.
    """
    try:
        cutoff = date.fromisoformat(cutoff_text or "")
    except ValueError:
        raise ReferenceDataError(
            f"cutoff '{cutoff_text}' is not YYYY-MM-DD") from None
    try:
        rows = read_reference_csv(reference_path)
    except (OSError, UnicodeError, csv.Error) as exc:
        raise ReferenceDataError(f"{reference_path}: {exc}") from None
    fail_on_pre_date(cutoff, rows.values())

    tests_by_script = {}
    for test_name, script_path in scripts:
        tests_by_script.setdefault(script_path, []).append(test_name)

    marks = {}
    found = {}  # ref id -> script path
    for script_path, test_names in tests_by_script.items():
        try:
            checks = list(_script_checks(script_path))
        except (OSError, ET.ParseError) as exc:
            if any(row["test"] in test_names for row in rows.values()):
                raise ReferenceDataError(f"{script_path}: {exc}") from None
            continue
        for event, position, check, note in checks:
            ref_id = check.get("ref")
            if ref_id is None:
                continue
            row = rows.get(ref_id)
            if row is None:
                raise ReferenceDataError(
                    f"{script_path}: check ref=\"{ref_id}\" has no reference "
                    "row")
            if ref_id in found:
                raise ReferenceDataError(
                    f"id '{ref_id}' is on two checks: in {found[ref_id]} and "
                    f"in {script_path}")
            found[ref_id] = script_path
            if not note.startswith(f"ref {ref_id}:"):
                raise ReferenceDataError(
                    f"{script_path}: check ref=\"{ref_id}\": the node before it "
                    f"is not a comment that begins with 'ref {ref_id}:'")
            if row["test"] not in test_names:
                raise ReferenceDataError(
                    f"{row} names test '{row['test']}', but its check is in "
                    f"{script_path}")
            verify_check_matches_row(check, row)
            marks.setdefault(script_path, {})[(event, position)] = ref_id

    for ref_id, row in rows.items():
        if ref_id not in found:
            raise ReferenceDataError(f"{row} has no check in the scripts")
    return marks
