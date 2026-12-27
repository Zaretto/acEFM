"""Unit tests for the reference-data loader and its use by run_validation.py.

A check that carries ref="<id>" is joined to the row of that id in the CSV that
<reference-data> of autotest.xml names. The suite stops before any test runs
when the two disagree or a row is dated on or after the cut-off. JSBSim is
replaced by a stand-in.

Run with: python -m unittest test_reference_data
"""

import contextlib
import io
import sys
import tempfile
import textwrap
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_validation as rv  # noqa: E402

NS = {"at": rv._NS}

HEADER = ("id,test,figure,manual_value,manual_unit,check_property,check_value,"
          "check_unit,derivation,limit,limit_basis,data_date,evidence,tests,"
          "known_deviation,deviation_limit,note")

def comment(ref_id):
    return f"<!-- ref {ref_id}: how the figure was read -->"


CHECK = (comment("demo-cruise-speed")
         + '<check ref="demo-cruise-speed" property="test/speed-kts" '
         'value="300.0" tol_abs="3.0"/>')

SCRIPT = textwrap.dedent("""\
    <?xml version="1.0"?>
    <runscript name="demo">
      <run start="0" end="10" dt="0.01">
        <event name="Measure">
          <condition>simulation/sim-time-sec ge 1.0</condition>
          {checks}
        </event>
      </run>
    </runscript>
    """)

STDOUT = (
    "    CHECK PASS: test/speed-kts = 301 expected 300 tol 3\n"
    "  EVENT PASS: Measure (1 of 1 checks passed) at time: 1.0\n")


def row(ref_id="demo-cruise-speed", test="demo", prop="test/speed-kts",
        value="300", limit="3", date="1995-03-01"):
    return (f"{ref_id},{test},demo-figure,{value},kt,{prop},{value},kt,direct,"
            f"{limit},chosen,{date},fitted,,,,")


class ReferenceDataTest(unittest.TestCase):
    def run_suite(self, rows, checks=CHECK, stdout=STDOUT,
                  cutoff="2020-01-01", script=None):
        """Run main() on a one-test aircraft; return the exit code."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        autotest = root / "autotest"
        (autotest / "validation-package").mkdir(parents=True)
        (autotest / "validation-package" / "tolerances.xml").write_text(
            "<validation-tolerances/>")
        (autotest / "reference").mkdir()
        (autotest / "reference" / "demo.csv").write_text(
            "\n".join([HEADER] + rows) + "\n")
        (autotest / "grp").mkdir()
        (autotest / "grp" / "demo.xml").write_text(
            script or SCRIPT.format(checks=checks))
        (autotest / "autotest.xml").write_text(textwrap.dedent(f"""\
            <autotest-suite aircraft="X">
              <reference-data file="reference/demo.csv" cutoff="{cutoff}"/>
              <test-group name="grp">
                <test name="demo" script="grp/demo.xml"/>
              </test-group>
            </autotest-suite>
            """))

        console = io.StringIO()
        argv = ["run_validation.py", "--aircraft", str(root)]
        with mock.patch.object(sys, "argv", argv), \
                mock.patch.object(rv, "resolve_jsbsim_exe",
                                  return_value=Path("JSBSim.exe")), \
                mock.patch.object(rv, "run_test",
                                  return_value=(0, stdout, "")) as run, \
                mock.patch.object(rv, "generate_plots", return_value={}), \
                contextlib.redirect_stdout(console):
            with self.assertRaises(SystemExit) as exit_info:
                rv.main()
        self.output = autotest / "output"
        self.console = console.getvalue()
        self.tests_run = run.call_count
        return exit_info.exception.code

    def assert_stopped(self, rows, *expected, **kwargs):
        self.assertEqual(2, self.run_suite(rows, **kwargs), self.console)
        self.assertEqual(0, self.tests_run, self.console)
        for text in expected:
            self.assertIn(text, self.console)

    def assert_ran(self, rows, **kwargs):
        self.assertEqual(0, self.run_suite(rows, **kwargs), self.console)
        self.assertEqual(1, self.tests_run)

    def result_refs(self):
        root = ET.parse(self.output / "grp.xml").getroot()
        return [c.get("ref") for c in
                root.findall("at:test/at:check-results/at:check", NS)]

    # -- the nine rules ----------------------------------------------------

    def test_a_row_without_an_id_stops_the_suite(self):
        self.assert_stopped([row(), row(ref_id="")], "line 3", "id")

    def test_a_duplicate_id_stops_the_suite_and_names_both_rows(self):
        self.assert_stopped([row(), row(value="310")],
                            "demo-cruise-speed", "line 2", "line 3")

    def test_a_row_with_no_check_stops_the_suite(self):
        self.assert_stopped([row(), row(ref_id="demo-orphan-row")],
                            "demo-orphan-row")

    def test_a_check_with_no_row_stops_the_suite(self):
        extra = (comment("demo-orphan-check") +
                 '<check ref="demo-orphan-check" property="test/speed-kts" '
                 'value="300" tol_abs="3"/>')
        self.assert_stopped([row()], "demo-orphan-check", checks=CHECK + extra)

    def test_a_value_that_differs_from_the_row_names_both_values(self):
        self.assert_stopped([row(value="310")], "300.0", "310",
                            "demo-cruise-speed")

    def test_a_check_without_tol_abs_stops_the_suite(self):
        self.assert_stopped([row()], "tol_abs", "demo-cruise-speed",
                            checks=CHECK.replace(' tol_abs="3.0"', ""))

    # -- the comment before a marked check ---------------------------------

    def assert_needs_comment(self, before, ref_id="abcd"):
        checks = (before + f'<check ref="{ref_id}" property="test/speed-kts" '
                  'value="300" tol_abs="3"/>')
        self.assert_stopped([row(ref_id=ref_id)], "demo.xml",
                            f"'ref {ref_id}:'", checks=checks)

    def test_a_marked_check_with_its_comment_runs(self):
        check = ('<check ref="abcd" property="test/speed-kts" value="300" '
                 'tol_abs="3"/>')
        for before in (comment("abcd"),
                       "<!--\n  ref abcd: on several\n  lines -->\n\n   "):
            with self.subTest(before=before):
                self.assert_ran([row(ref_id="abcd")], checks=before + check)
                self.assertEqual(["abcd"], self.result_refs())

    def test_a_marked_check_without_a_comment_stops_the_suite(self):
        self.assert_needs_comment("")

    def test_a_comment_for_another_id_does_not_count(self):
        self.assert_needs_comment(comment("abcd"), ref_id="abc")
        self.assert_needs_comment(comment("abc"))

    def test_a_comment_without_the_colon_does_not_count(self):
        self.assert_needs_comment("<!-- ref abcd how it was read -->")

    def test_the_comment_must_start_with_the_id(self):
        self.assert_needs_comment("<!-- see ref abcd: how it was read -->")

    def test_an_element_between_comment_and_check_stops_the_suite(self):
        self.assert_needs_comment(
            comment("abcd") + '<set name="test/a" value="1"/>')

    def test_text_between_comment_and_check_stops_the_suite(self):
        self.assert_needs_comment(comment("abcd") + "stray")

    def test_a_comment_outside_the_event_does_not_count(self):
        script = SCRIPT.replace('<event name="Measure">',
                                comment("demo-cruise-speed")
                                + '<event name="Measure">')
        checks = CHECK.replace(comment("demo-cruise-speed"), "")
        self.assert_stopped([row()], "'ref demo-cruise-speed:'",
                            script=script.format(checks=checks))

    def test_a_row_dated_on_the_cutoff_stops_the_suite(self):
        self.assert_stopped([row(date="2020-01-01")],
                            "demo-cruise-speed", "2020-01-01")

    def test_a_month_date_counts_as_its_last_day(self):
        self.assert_stopped([row(date="2020-06")],
                            "demo-cruise-speed", "2020-06")
        # The last day of June is after a cut-off in the middle of June.
        self.assert_stopped([row(date="2020-06")], "2020-06",
                            cutoff="2020-06-15")
        self.assert_ran([row(date="2019-12")])

    # -- the other comparisons --------------------------------------------

    def test_property_limit_unit_and_tol_rel_must_agree_with_the_row(self):
        self.assert_stopped([row(prop="test/other")], "test/other",
                            "test/speed-kts")
        self.assert_stopped([row(limit="4")], "3.0", "4")
        self.assert_stopped([row()], "tol_rel",
                            checks=CHECK.replace("/>", ' tol_rel="0.1"/>'))
        self.assert_stopped([row()], "fps",
                            checks=CHECK.replace("/>", ' unit="fps"/>'))

    def test_numbers_agree_to_within_1e_9(self):
        checks = (comment("demo-mach") +
                  '<check ref="demo-mach" property="test/mach" value="0.92" '
                  'tol_abs="0.035"/>')

        def mach(value="0.92", limit="0.035"):
            return row(ref_id="demo-mach", prop="test/mach", value=value,
                       limit=limit)

        stdout = (
            "    CHECK PASS: test/mach = 0.92 expected 0.92 tol 0.035\n"
            "  EVENT PASS: Measure (1 of 1 checks passed) at time: 1.0\n")
        for agreeing in (mach(), mach(value="0.9200000000001"),
                         mach(limit="0.0350000000001")):
            self.assert_ran([agreeing], checks=checks, stdout=stdout)
        self.assert_stopped([mach(value="0.920001")], "value", "0.920001",
                            checks=checks)
        self.assert_stopped([mach(limit="0.035001")], "tol_abs", "0.035001",
                            checks=checks)

    def test_a_value_that_is_not_a_number_stops_the_suite(self):
        self.assert_stopped([row()], "nan",
                            checks=CHECK.replace("300.0", "nan"))

    def test_a_row_must_name_the_test_that_carries_its_check(self):
        self.assert_stopped([row(test="demo-other")], "demo-other")

    def test_an_id_on_two_checks_stops_the_suite(self):
        self.assert_stopped([row()], "two checks", checks=CHECK + CHECK)

    def test_an_empty_required_field_stops_the_suite(self):
        self.assert_stopped([row(date="")], "data_date")

    # -- marking the results ----------------------------------------------

    def test_an_unknown_evidence_value_stops_the_load(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "demo.csv"
        for bad in ("held_out", ""):
            path.write_text(
                "\n".join([HEADER, row().replace(",fitted,", f",{bad},")])
                + "\n")
            with self.assertRaisesRegex(
                    rv.ReferenceDataError,
                    f"row 'demo-cruise-speed'.*evidence '{bad}' is not one of"):
                rv.read_reference_csv(path)

    def test_results_are_joined_by_position_past_a_check_error(self):
        checks = ('<check property="test/missing" value="1"/>'
                  '<check property="test/speed-kts" value="1" tol_abs="1"/>'
                  + CHECK)
        stdout = (
            "    CHECK ERROR: property 'test/missing' does not exist\n"
            "    CHECK PASS: a caption = 1 expected 1 tol 1\n"
            "    CHECK PASS: test/speed-kts = 301 expected 300 tol 3\n"
            "  EVENT FAIL: Measure (1 of 3 checks failed) at time: 1.0\n")
        self.run_suite([row()], checks=checks, stdout=stdout)
        self.assertEqual([None, "demo-cruise-speed"], self.result_refs())

    def test_positions_start_again_at_each_event_and_firing(self):
        script = textwrap.dedent(f"""\
            <?xml version="1.0"?>
            <runscript name="demo">
              <run start="0" end="10" dt="0.01">
                <event name="Setup">
                  <condition>simulation/sim-time-sec ge 1.0</condition>
                  <check property="test/gear" value="0" tol_abs="1"/>
                  <check property="test/flap" value="0" tol_abs="1"/>
                </event>
                <event name="Measure" persistent="true">
                  <condition>simulation/sim-time-sec ge 2.0</condition>
                  {CHECK}
                  <check property="test/gear" value="0" tol_abs="1"/>
                </event>
              </run>
            </runscript>
            """)
        firing = (
            "    CHECK PASS: test/speed-kts = 301 expected 300 tol 3\n"
            "    CHECK PASS: test/gear = 0 expected 0 tol 1\n"
            "  EVENT PASS: Measure (2 of 2 checks passed) at time: {}\n")
        stdout = (
            "    CHECK PASS: test/gear = 0 expected 0 tol 1\n"
            "    CHECK PASS: test/flap = 0 expected 0 tol 1\n"
            "  EVENT PASS: Setup (2 of 2 checks passed) at time: 1.0\n"
            + firing.format("2.0") + firing.format("2.01"))
        self.assert_ran([row()], script=script, stdout=stdout)
        marked = "demo-cruise-speed"
        self.assertEqual([None, None, marked, None, marked, None],
                         self.result_refs())


if __name__ == "__main__":
    unittest.main()
