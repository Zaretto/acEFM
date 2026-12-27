"""Unit tests for the promote rules of run_validation.py.

--promote copies an output over its recording when the test passed, where a
failed check inside the declared deviation of its reference row counts as
passed. A test whose data source is protected, or that carries reference
figures, is promoted only when named exactly. JSBSim is replaced by a stand-in
that writes the output file.

Run with: python -m unittest test_promote_rules
"""

import contextlib
import io
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_validation as rv  # noqa: E402

HEADER = ("id,test,figure,manual_value,manual_unit,check_property,check_value,"
          "check_unit,derivation,limit,limit_basis,data_date,evidence,tests,"
          "known_deviation,deviation_limit,note")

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

PLAIN_CHECK = '<check property="test/speed-kts" value="300" tol_abs="3"/>'
MARKED_CHECK = ('<!-- ref demo-speed: how the figure was read -->'
                '<check ref="demo-speed" property="test/speed-kts" '
                'value="300" tol_abs="3"/>')

OLD = "Time,v\n0,0\n"
NEW = "Time,v\n0,1\n"


def check_line(actual):
    word = "PASS" if abs(actual - 300) <= 3 else "FAIL"
    return f"    CHECK {word}: test/speed-kts = {actual} expected 300 tol 3\n"


def event_line(word, total):
    verb = "passed" if word == "PASS" else "failed"
    return (f"  EVENT {word}: Measure ({total} of {total} checks {verb}) "
            "at time: 1.0\n")


def row(known="", bound=""):
    return ("demo-speed,demo,demo-figure,300,kt,test/speed-kts,300,kt,direct,"
            f"3,chosen,1995-03-01,fitted,,{known},{bound},")


class PromoteRulesTest(unittest.TestCase):
    def promote(self, *args, source="predicted", checks=PLAIN_CHECK,
                rows=(), actual=(301,), extra_stdout="", run=None):
        """Run main() --promote on a one-test aircraft.

        args follow --promote on the command line. actual holds the value of
        each check line JSBSim prints. run, if given, is the (return code,
        stdout, stderr) of the stand-in in place of what actual describes.
        """
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        autotest = root / "autotest"
        package = autotest / "validation-package"
        for folder in (package, autotest / "grp", autotest / "output",
                       autotest / "reference"):
            folder.mkdir(parents=True)
        (package / "tolerances.xml").write_text("<validation-tolerances/>")
        (package / "demo.csv").write_text(OLD)
        (autotest / "grp" / "demo.xml").write_text(
            SCRIPT.format(checks=checks))

        reference = ""
        if rows:
            (autotest / "reference" / "demo.csv").write_text(
                "\n".join([HEADER, *rows]) + "\n")
            reference = ('<reference-data file="reference/demo.csv" '
                         'cutoff="2020-01-01"/>')
        data_source = f'<data-source level="{source}"/>' if source else ""
        (autotest / "autotest.xml").write_text(textwrap.dedent(f"""\
            <autotest-suite aircraft="X">
              {reference}
              <test-group name="grp">
                <test name="demo" script="grp/demo.xml">
                  {data_source}
                  <output-file name="autotest/output/demo.csv"
                               baseline="demo.csv"/>
                </test>
              </test-group>
            </autotest-suite>
            """))

        word = "FAIL" if any(abs(a - 300) > 3 for a in actual) else "PASS"
        stdout = ("".join(check_line(a) for a in actual) + extra_stdout
                  + event_line(word, checks.count("<check ")))

        def jsbsim(*unused, **ignored):
            (autotest / "output" / "demo.csv").write_text(NEW)
            return run or ((1 if word == "FAIL" else 0), stdout, "")

        console = io.StringIO()
        argv = ["run_validation.py", "--aircraft", str(root), "--promote",
                *args]
        with mock.patch.object(sys, "argv", argv), \
                mock.patch.object(rv, "resolve_jsbsim_exe",
                                  return_value=Path("JSBSim.exe")), \
                mock.patch.object(rv, "run_test", side_effect=jsbsim), \
                contextlib.redirect_stdout(console):
            with self.assertRaises(SystemExit) as exit_info:
                rv.main()
        self.assertEqual(0, exit_info.exception.code, console.getvalue())
        self.console = console.getvalue()
        self.recording = (package / "demo.csv").read_text()

    def assert_promoted(self, reason):
        self.assertIn("Promoted: autotest/output/demo.csv", self.console)
        self.assertIn(reason, self.console)
        self.assertNotEqual(OLD, self.recording)

    def assert_skipped(self, reason):
        self.assertIn("Skipped: demo", self.console)
        self.assertIn(reason, self.console)
        self.assertEqual(OLD, self.recording)

    def test_a_failing_test_with_no_reference_row_is_skipped(self):
        self.promote(actual=(310,))
        self.assert_skipped("test failed")

    def test_a_failure_inside_the_declared_deviation_is_promoted(self):
        self.promote("demo", source="handbook", checks=MARKED_CHECK,
                     rows=[row("true", "10")], actual=(307,))
        self.assert_promoted("declared deviation: demo-speed")

    def test_a_failure_beyond_the_declared_deviation_is_skipped(self):
        self.promote("demo", source="handbook", checks=MARKED_CHECK,
                     rows=[row("true", "10")], actual=(315,))
        self.assert_skipped("beyond deviation bound")

    def test_a_group_promote_leaves_a_handbook_test_alone(self):
        self.promote("grp", source="handbook")
        self.assert_skipped("protected data source")

    def test_an_exactly_named_handbook_test_is_promoted(self):
        self.promote("demo", source="handbook")
        self.assert_promoted("(passed)")

    # -- which promotes are protected --------------------------------------

    def test_whole_suite_and_prefix_promotes_are_protected(self):
        for args in ((), ("de",)):
            with self.subTest(args=args):
                self.promote(*args, source="handbook")
                self.assert_skipped("protected data source")

    def test_recorded_missing_and_unknown_sources_are_protected(self):
        for source in ("recorded", "", "guesswork"):
            with self.subTest(source=source):
                self.promote(source=source)
                self.assert_skipped("protected data source")
                self.assertIn("WARNING", self.console)

    def test_predicted_and_estimated_sources_are_not_protected(self):
        for source in ("predicted", "estimated"):
            with self.subTest(source=source):
                self.promote(source=source)
                self.assert_promoted("(passed)")

    def test_a_test_with_a_marked_check_is_protected(self):
        self.promote(source="predicted", checks=MARKED_CHECK, rows=[row()])
        self.assert_skipped("protected data source")

    # -- what counts as passed ---------------------------------------------

    def test_an_unmarked_failure_beside_a_declared_one_is_skipped(self):
        self.promote("demo", checks=MARKED_CHECK + PLAIN_CHECK,
                     rows=[row("true", "10")], actual=(307, 310))
        self.assert_skipped("test failed")

    def test_a_failed_condition_beside_a_passing_reference_is_skipped(self):
        self.promote("demo", checks=MARKED_CHECK + PLAIN_CHECK,
                     rows=[row()], actual=(301, 310))
        self.assert_skipped("test failed")

    def test_a_deviation_needs_the_flag_and_a_bound(self):
        for known, bound in (("false", "10"), ("", "10"), ("true", "")):
            with self.subTest(known=known, bound=bound):
                self.promote("demo", checks=MARKED_CHECK,
                             rows=[row(known, bound)], actual=(307,))
                self.assert_skipped("test failed")

    def test_a_check_whose_result_cannot_be_read_is_not_a_pass(self):
        self.promote("demo", checks=MARKED_CHECK + PLAIN_CHECK,
                     rows=[row("true", "10")], actual=(307,),
                     extra_stdout="    CHECK ERROR: test/none not found\n")
        self.assert_skipped("test failed")

    # -- failed runs that leave an output file ------------------------------

    def test_the_output_of_a_run_ended_by_an_exception_is_skipped(self):
        stderr = ("FATAL ERROR: JSBSim terminated with an exception.\n"
                  "The message was: no such property\n")
        self.promote("demo", run=(1, "", stderr))
        self.assert_skipped("test failed: JSBSim.exe failed: no such property")

    def test_the_output_of_a_run_that_fires_no_check_event_is_skipped(self):
        self.promote("demo", run=(0, "", ""))
        self.assert_skipped("test failed: check event 'Measure' never fired")


if __name__ == "__main__":
    unittest.main()
