"""Unit tests for how a reference row stands when its check is not evidence.

A marked check is evidence only if the condition it was measured at held: a
check without a ref in the same event that fails or cannot be evaluated gives
each marked check of the event the result "condition not met". A marked check
that JSBSim cannot evaluate reads "not evaluated". JSBSim is replaced by a
stand-in.

Run with: python -m unittest test_test_condition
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

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import run_validation as rv  # noqa: E402

try:
    from lxml import etree
except ImportError:
    etree = None

NS = {"at": rv._NS, "fo": "http://www.w3.org/1999/XSL/Format"}
RED = "#CC0000"

HEADER = ("id,test,figure,manual_value,manual_unit,check_property,check_value,"
          "check_unit,derivation,limit,limit_basis,data_date,evidence,tests,"
          "known_deviation,deviation_limit,note")

# id, property, evidence, deviation reason and bound
ROWS = (
    ("demo-held", "test/held", "held-out", "", ""),
    ("demo-fitted", "test/fitted", "fitted", "", ""),
    ("demo-declared", "test/declared", "held-out", "Known shortfall", "20"),
)

SCRIPT = textwrap.dedent("""\
    <?xml version="1.0"?>
    <runscript name="demo">
      <run start="0" end="10" dt="0.01">
        <event name="Measure">
          <condition>simulation/sim-time-sec ge 1.0</condition>
          <check property="test/condition" value="1" tol_abs="0.1"/>
          {measure}
        </event>
        <event name="Other">
          <condition>simulation/sim-time-sec ge 2.0</condition>
          <check property="test/other" value="1" tol_abs="0.1"/>
        </event>
      </run>
    </runscript>
    """)

# What JSBSim prints for each check of "Measure" when all is well.
GOOD = {"condition": 1, "held": 100, "fitted": 100, "declared": 100}
UNREADABLE = "    CHECK ERROR: property does not exist\n"


def check(row):
    ref_id, prop = row[0], row[1]
    return (f"<!-- ref {ref_id}: how the figure was read -->"
            f'<check ref="{ref_id}" property="{prop}" value="100" '
            'tol_abs="3"/>')


def csv_line(row):
    ref_id, prop, evidence, reason, bound = row
    return (f"{ref_id},demo,,100,kt,{prop},100,kt,direct,3,chosen,1995-03-01,"
            f"{evidence},,{reason},{bound},")


def check_line(name, actual):
    """Return the line of one check; actual None is a CHECK ERROR."""
    if actual is None:
        return UNREADABLE
    value, limit = (1, 0.1) if name in ("condition", "other") else (100, 3)
    good = isinstance(actual, (int, float)) and abs(actual - value) <= limit
    return (f"    CHECK {'PASS' if good else 'FAIL'}: test/{name} = {actual} "
            f"expected {value} tol {limit}\n")


def jsbsim_stdout(measure, other=1):
    return ("".join(check_line(n, a) for n, a in measure.items())
            + "  EVENT FAIL: Measure (0 of 4 checks failed) at time: 1.0\n"
            + check_line("other", other)
            + "  EVENT PASS: Other (1 of 1 checks passed) at time: 2.0\n")


class TestConditionTest(unittest.TestCase):
    def run_suite(self, other=1, **measure):
        """Run main() with the given values in place of those of GOOD."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        autotest = root / "autotest"
        for folder in ("validation-package", "reference", "grp"):
            (autotest / folder).mkdir(parents=True)
        (autotest / "validation-package" / "tolerances.xml").write_text(
            "<validation-tolerances/>")
        (autotest / "reference" / "demo.csv").write_text(
            "\n".join([HEADER] + [csv_line(r) for r in ROWS]) + "\n")
        (autotest / "grp" / "demo.xml").write_text(
            SCRIPT.format(measure="".join(check(r) for r in ROWS)))
        (autotest / "autotest.xml").write_text(textwrap.dedent("""\
            <autotest-suite aircraft="X">
              <reference-data file="reference/demo.csv" cutoff="2020-01-01"/>
              <test-group name="grp">
                <test name="demo" script="grp/demo.xml"/>
              </test-group>
            </autotest-suite>
            """))
        stdout = jsbsim_stdout(dict(GOOD, **measure), other)
        argv = ["run_validation.py", "--aircraft", str(root)]
        with mock.patch.object(sys, "argv", argv), \
                mock.patch.object(rv, "resolve_jsbsim_exe",
                                  return_value=Path("JSBSim.exe")), \
                mock.patch.object(rv, "run_test",
                                  return_value=(1, stdout, "")), \
                mock.patch.object(rv, "generate_plots", return_value={}), \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit):
                rv.main()
        self.output = autotest / "output"

    def points(self):
        root = ET.parse(self.output / "grp.xml").getroot()
        return {p.get("ref"): p.attrib for p in
                root.findall("at:reference-points/at:point", NS)}

    def results(self):
        return {ref: p["result"] for ref, p in self.points().items()}

    def held_out(self):
        root = ET.parse(self.output / "grp.xml").getroot()
        return root.findtext("at:metadata/at:held-out", namespaces=NS)

    def check_lines(self):
        (path,) = self.output.glob("validation_report_*.txt")
        return [line.strip() for line in path.read_text().splitlines()
                if line.strip().startswith("check demo-")]

    def transform(self, stylesheet):
        xslt = etree.XSLT(etree.parse(str(HERE / "schema" / stylesheet)))
        return xslt(etree.parse(str(self.output / "grp.xml"))).getroot()

    def assert_condition_not_met(self):
        self.assertEqual(dict.fromkeys(
            ("demo-held", "demo-fitted", "demo-declared"),
            "condition not met"), self.results())

    def test_an_unmarked_failure_takes_every_marked_row_of_the_event(self):
        self.run_suite(condition=2)
        self.assert_condition_not_met()
        self.assertEqual("100 kt", self.points()["demo-held"]["model"])
        self.assertEqual("2 reference figures held out, 2 not met",
                         self.held_out())

    def test_not_met_and_declared_give_way_to_the_condition(self):
        self.run_suite(condition=2, held=200, declared=110)
        self.assert_condition_not_met()
        self.assertEqual("200 kt", self.points()["demo-held"]["model"])
        self.assertNotIn("reason", self.points()["demo-declared"])

    def test_an_unmarked_check_that_cannot_be_evaluated_does_the_same(self):
        for actual in (None, "nan"):
            with self.subTest(actual=actual):
                self.run_suite(condition=actual)
                self.assert_condition_not_met()

    def test_a_failure_in_another_event_leaves_the_rows_as_they_are(self):
        for other in (2, None):
            with self.subTest(other=other):
                self.run_suite(other=other)
                self.assertEqual(
                    {"demo-held": "pass",
                     "demo-fitted": "within limit, fitted",
                     "demo-declared": "pass"}, self.results())

    def test_a_marked_failure_is_no_condition_for_the_other_rows(self):
        self.run_suite(held=200, declared=110)
        self.assertEqual({"demo-held": "not met",
                          "demo-fitted": "within limit, fitted",
                          "demo-declared": "not met, declared"},
                         self.results())

    def test_a_marked_check_that_cannot_be_evaluated_is_not_evaluated(self):
        for actual in (None, "nan", "-nan(ind)"):
            with self.subTest(actual=actual):
                self.run_suite(held=actual)
                self.assertEqual("not evaluated", self.results()["demo-held"])
                self.assertNotIn("model", self.points()["demo-held"])
                self.assertEqual("2 reference figures held out, 1 not met",
                                 self.held_out())
                self.assertIn("check demo-held: not evaluated, held out",
                              self.check_lines())

    def test_the_text_report_says_condition_not_met_and_declared(self):
        self.run_suite(condition=2)
        self.assertEqual(
            ["check demo-held: condition not met, held out",
             "check demo-fitted: condition not met, fitted",
             "check demo-declared: condition not met, held out"],
            self.check_lines())
        self.run_suite(declared=110, held=200)
        self.assertEqual(
            ["check demo-held: FAIL, held out",
             "check demo-fitted: PASS, fitted",
             "check demo-declared: FAIL, declared, held out"],
            self.check_lines())
        self.run_suite(declared=130)
        self.assertIn("check demo-declared: FAIL, held out",
                      self.check_lines())

    @unittest.skipIf(etree is None, "lxml is not installed")
    def test_the_report_validates_against_the_schema(self):
        schema = etree.XMLSchema(etree.parse(
            str(HERE / "schema" / "autotest-results.xsd")))
        for measure in ({"condition": 2}, {"held": None}):
            self.run_suite(**measure)
            schema.assertValid(etree.parse(str(self.output / "grp.xml")))

    @unittest.skipIf(etree is None, "lxml is not installed")
    def test_the_html_page_styles_them_as_failures(self):
        for measure, expected in (({"condition": 2}, "condition not met"),
                                  ({"held": None}, "not evaluated")):
            self.run_suite(**measure)
            page = self.transform("autotest-report-html.xslt")
            (table,) = page.xpath('//table[@class="data reference"]')
            cells = [tr.findall("td")[7] for tr in table.findall(".//tr")
                     if len(tr.findall("td")) == 8
                     and "demo-held" in "".join(tr.itertext())]
            self.assertEqual(expected, "".join(cells[0].itertext()).strip())
            self.assertEqual("fail", cells[0].get("class").strip())

    @unittest.skipIf(etree is None, "lxml is not installed")
    def test_no_page_shows_a_pass_for_a_check_whose_condition_failed(self):
        self.run_suite(condition=2)
        page = self.transform("autotest-report-html.xslt")
        (table,) = page.xpath('//table[@class="data checks"]')
        cells = {tr[0].text: tr[5] for tr in table.findall(".//tr")[1:]}
        for name in ("test/held", "test/fitted", "test/declared"):
            self.assertEqual("fail", cells[name].get("class").strip(), name)
            self.assertTrue(" ".join("".join(cells[name].itertext()).split())
                            .startswith("condition not met"), name)
        self.assertEqual("pass", cells["test/other"].get("class").strip())

        flow = self.transform("autotest-report-fo.xslt")
        blocks = {}
        for row in flow.iter(f"{{{NS['fo']}}}table-row"):
            row = list(row)
            if len(row) == 7:
                blocks[row[0][0].text] = row[5][0]
            elif len(row) == 8 and row[7][0].text == "condition not met":
                blocks.setdefault("table", []).append(row[7][0])
        self.assertEqual(3, len(blocks["table"]))
        for block in blocks["table"] + [blocks["test/held"],
                                        blocks["test/fitted"]]:
            self.assertEqual(RED, block.get("color"))
            self.assertIn("condition not met", "".join(block.itertext()))


if __name__ == "__main__":
    unittest.main()
