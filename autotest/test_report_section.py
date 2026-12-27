"""Unit tests for the "Validation against reference data" section of the reports.

A group report lists the reference rows of its tests ahead of the per-test
pages, held-out rows first, with what the model gave, its error and limit and
how each row stands. The report, the summary page and the text report state how
many reference figures are held out. A marked check shows the evidence of its
row beside its result. JSBSim is replaced by a stand-in.

Run with: python -m unittest test_report_section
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
from reference_data import COLUMNS  # noqa: E402

try:
    from lxml import etree
except ImportError:
    etree = None

NS = {"at": rv._NS, "fo": "http://www.w3.org/1999/XSL/Format"}
TITLE = "Validation against reference data"
CLASSIFICATION = "Example Restricted"

HEADER = ("id,test,figure,manual_value,manual_unit,check_property,check_value,"
          "check_unit,derivation,limit,limit_basis,data_date,evidence,tests,"
          "known_deviation,deviation_limit,note")

# id, figure, reference value, property, check value, evidence, tests sentence,
# deviation reason and bound
ROWS = (
    ("demo-fitted", "demo-first", "51.4", "test/a", "100", "fitted", "", "", ""),
    ("demo-fitted-short", "demo-short", "200", "test/b", "200", "fitted", "",
     "", ""),
    ("demo-held", "demo-second", "154.3", "test/c", "300", "held-out",
     "Tests the second setting", "", ""),
    ("demo-declared", "demo-part", "400", "test/d", "400", "held-out",
     "Tests part power", "Model law differs at part power", "20"),
    ("demo-beyond", "demo-part", "500", "test/e", "500", "held-out", "",
     "Known shortfall", "5"),
    ("demo-late", "", "600", "test/f", "600", "held-out", "", "", ""),
)

ACTUAL = {"test/a": 99, "test/b": 250, "test/c": 302, "test/d": 410,
          "test/e": 550}

HELD_OUT = "3 reference figures held out, 1 not met, 1 row not run"

# A check of the same event that asserts no reference figure.
UNMARKED = '<check property="test/g" value="700" tol_abs="3"/>'

SCRIPT = textwrap.dedent("""\
    <?xml version="1.0"?>
    <runscript name="demo">
      <run start="0" end="10" dt="0.01">
        <event name="Measure">
          <condition>simulation/sim-time-sec ge 1.0</condition>
          {measure}
        </event>
        <event name="Late">
          <condition>simulation/sim-time-sec ge 20.0</condition>
          {late}
        </event>
      </run>
    </runscript>
    """)


def check(row):
    ref_id, prop, value = row[0], row[3], row[4]
    return (f"<!-- ref {ref_id}: how the figure was read -->"
            f'<check ref="{ref_id}" property="{prop}" value="{value}" '
            'tol_abs="3"/>')


def csv_line(row):
    ref_id, figure, manual, prop, value, evidence, tests, reason, bound = row
    return (f"{ref_id},demo,{figure},{manual},m/s,{prop},{value},kt,converted,"
            f"3,chosen,1995-03-01,{evidence},{tests},{reason},{bound},")


def jsbsim_stdout():
    lines = []
    for row in ROWS[:5]:
        prop, value = row[3], row[4]
        actual = ACTUAL[prop]
        verdict = "PASS" if abs(actual - float(value)) <= 3 else "FAIL"
        lines.append(f"    CHECK {verdict}: {prop} = {actual} expected {value} "
                     "tol 3")
    lines.append("    CHECK PASS: test/g = 700 expected 700 tol 3")
    lines.append("  EVENT FAIL: Measure (3 of 6 checks failed) at time: 1.0")
    return "\n".join(lines) + "\n"


# A per-test page with a recording comparison and its plot.
RECORDED = textwrap.dedent(f"""\
    <autotest-report xmlns="{rv._NS}">
      <metadata><title>T</title></metadata>
      <summary passed="1" failed="0" errors="0" total="1"/>
      <test name="demo">
        <result status="pass" properties-passed="1" properties-total="1"/>
        <property-results>
          <property name="test/recorded" max-delta="0" passed="true"/>
        </property-results>
        <check-results>
          <check property="test/checked" expected="1" actual="1" tolerance="0"
                 passed="true"/>
        </check-results>
        <plots><plot file="demo.png"/></plots>
      </test>
    </autotest-report>
    """)


class ReportSectionTest(unittest.TestCase):
    def run_suite(self, reference=True):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        autotest = root / "autotest"
        (autotest / "validation-package").mkdir(parents=True)
        (autotest / "validation-package" / "tolerances.xml").write_text(
            "<validation-tolerances/>")
        (autotest / "reference").mkdir()
        (autotest / "reference" / "demo.csv").write_text(
            "\n".join([HEADER] + [csv_line(r) for r in ROWS]) + "\n")
        script = SCRIPT.format(
            measure="".join(check(r) for r in ROWS[:5]) + UNMARKED,
            late=check(ROWS[5]))
        if not reference:
            script = SCRIPT.format(
                measure='<check property="test/a" value="100" tol_abs="3"/>',
                late="")
        (autotest / "grp").mkdir()
        (autotest / "grp" / "demo.xml").write_text(script)
        element = ('<reference-data file="reference/demo.csv" '
                   'cutoff="2020-01-01"/>') if reference else ""
        (autotest / "autotest.xml").write_text(textwrap.dedent(f"""\
            <autotest-suite aircraft="X" classification="{CLASSIFICATION}">
              {element}
              <test-group name="grp">
                <test name="demo" script="grp/demo.xml"/>
              </test-group>
            </autotest-suite>
            """))

        argv = ["run_validation.py", "--aircraft", str(root)]
        stdout = jsbsim_stdout() if reference else ""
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

    def transform(self, report, stylesheet):
        xslt = etree.XSLT(etree.parse(str(HERE / "schema" / stylesheet)))
        return xslt(etree.parse(str(self.output / report)))

    def points(self):
        root = ET.parse(self.output / "grp.xml").getroot()
        return {p.get("ref"): p.attrib for p in
                root.findall("at:reference-points/at:point", NS)}

    def held_out(self, report):
        root = ET.parse(self.output / report).getroot()
        return root.findtext("at:metadata/at:held-out", namespaces=NS)

    def test_the_report_lists_every_row_with_how_it_stands(self):
        self.run_suite()
        points = self.points()
        self.assertEqual(
            {"demo-fitted": "within limit, fitted",
             "demo-fitted-short": "not met",
             "demo-held": "pass",
             "demo-declared": "not met, declared",
             "demo-beyond": "not met",
             "demo-late": "not run"},
            {ref: p["result"] for ref, p in points.items()})
        self.assertEqual("demo", points["demo-held"]["test"])
        self.assertEqual("300 kt", points["demo-held"]["value"])
        self.assertEqual("154.3 m/s", points["demo-held"]["reference"])
        self.assertEqual("302 kt", points["demo-held"]["model"])
        self.assertEqual("+2 kt (+0.7%)", points["demo-held"]["error"])
        self.assertEqual("-1 kt (-1.0%)", points["demo-fitted"]["error"])
        self.assertEqual("+/- 3 kt", points["demo-held"]["limit"])
        self.assertEqual("demo-second", points["demo-held"]["figure"])
        self.assertEqual("demo-late", points["demo-late"]["figure"])
        self.assertNotIn("model", points["demo-late"])
        self.assertNotIn("error", points["demo-late"])

    def test_a_check_value_of_zero_gives_an_error_without_a_percentage(self):
        row = dict(zip(COLUMNS, [""] * len(COLUMNS)), id="demo-zero",
                   check_value="0.0", limit="0.05", evidence="fitted")
        result = rv.TestResult(rv.TestSpec("demo", "grp/demo.xml"))
        measured = rv.CheckResult("test/z", -0.01, 0.0, 0.05, True)
        measured.ref = "demo-zero"
        result.check_results.append(measured)
        root = ET.Element("autotest-report")
        rv.add_reference_points(root, [row], [result])
        point = root.find("reference-points/point").attrib
        self.assertEqual("-0.01", point["error"])
        self.assertEqual("+/- 0.05", point["limit"])

    def test_an_error_keeps_the_digits_of_a_large_value(self):
        self.assertEqual("+12345 u (+61.7%)",
                         rv.format_error(32345, 20000, "u"))

    def test_an_error_against_a_negative_value_keeps_its_sign(self):
        self.assertEqual("+10 u (+5.0%)", rv.format_error(-190, -200, "u"))

    def test_a_declared_deviation_counts_as_not_met(self):
        row = {"id": "demo-declared", "figure": "demo-part",
               "evidence": "held-out", "known_deviation": "Known shortfall",
               "deviation_limit": "20"}
        points = [(row, "not met, declared", None)]
        with mock.patch.object(rv, "judge_reference_points",
                               return_value=points):
            self.assertEqual("1 reference figure held out, 1 not met",
                             rv.held_out_statement([row], []))

    def test_the_count_is_of_figures_not_of_rows(self):
        rows = [{"id": i, "figure": "one", "evidence": "held-out",
                 "known_deviation": "", "deviation_limit": ""}
                for i in ("left", "right")]
        result = rv.TestResult(rv.TestSpec("demo", "grp/demo.xml"))
        for ref_id in ("left", "right"):
            failed = rv.CheckResult("test/x", 2.0, 1.0, 0.1, False)
            failed.ref = ref_id
            result.check_results.append(failed)
        self.assertEqual("1 reference figure held out, 1 not met",
                         rv.held_out_statement(rows, [result]))

    def test_the_held_out_count_is_in_the_report_and_the_summary(self):
        self.run_suite()
        self.assertEqual(HELD_OUT, self.held_out("grp.xml"))
        self.assertEqual(HELD_OUT, self.held_out("summary.xml"))

    def test_the_text_report_shows_the_count_and_the_evidence_of_checks(self):
        self.run_suite()
        (path,) = self.output.glob("validation_report_*.txt")
        lines = [line.strip() for line in path.read_text().splitlines()]
        self.assertIn(f"Reference data: {HELD_OUT}", lines)
        self.assertEqual(
            ["check demo-fitted: PASS, fitted",
             "check demo-fitted-short: FAIL, fitted",
             "check demo-held: PASS, held out",
             "check demo-declared: FAIL, declared, held out",
             "check demo-beyond: FAIL, held out"],
            [line for line in lines if line.startswith("check ")])

    @unittest.skipIf(etree is None, "lxml is not installed")
    def test_the_html_page_shows_the_evidence_beside_each_marked_check(self):
        self.run_suite()
        page = self.transform("grp.xml", "autotest-report-html.xslt").getroot()
        (table,) = page.xpath('//table[@class="data checks"]')
        cells = {}
        for tr in table.findall(".//tr")[1:]:
            row = tr.findall("td")
            cells[row[0].text] = (" ".join("".join(row[5].itertext()).split()),
                                  row[5].get("class", "").strip())
        self.assertEqual(("PASS, fitted", ""), cells["test/a"])
        self.assertEqual(("FAIL, fitted", "fail"), cells["test/b"])
        self.assertEqual(("PASS, held out", "pass"), cells["test/c"])
        self.assertEqual(("PASS", "pass"), cells["test/g"])

    @unittest.skipIf(etree is None, "lxml is not installed")
    def test_the_pdf_page_shows_the_evidence_beside_each_marked_check(self):
        self.run_suite()
        flow = self.transform("grp.xml", "autotest-report-fo.xslt").getroot()
        cells = {}
        for row in flow.iter(f"{{{NS['fo']}}}table-row"):
            row = list(row)
            if len(row) == 7:
                block = row[5][0]
                cells[row[0][0].text] = (
                    " ".join("".join(block.itertext()).split()),
                    block.get("color"))
        self.assertEqual(("PASS, fitted", None), cells["test/a"])
        self.assertEqual(("FAIL, fitted", "#CC0000"), cells["test/b"])
        self.assertEqual(("PASS, held out", "#1A7A1A"), cells["test/c"])
        self.assertEqual(("PASS", "#1A7A1A"), cells["test/g"])

    @unittest.skipIf(etree is None, "lxml is not installed")
    def test_the_recording_comparison_stands_under_its_own_heading(self):
        for name in ("autotest-report-html.xslt", "autotest-report-fo.xslt"):
            xslt = etree.XSLT(etree.parse(str(HERE / "schema" / name)))
            page = xslt(etree.fromstring(RECORDED)).getroot()
            parts = []
            for element in page.iter():
                parts.extend((element.text or "", element.get("src", ""),
                              element.tail or ""))
            text = " ".join(" ".join(parts).split())
            heading = text.index("Regression against recordings")
            self.assertLess(text.index("test/checked"), heading, name)
            self.assertLess(heading, text.index("test/recorded"), name)
            self.assertLess(heading, text.index("demo.png"), name)

    def test_a_suite_without_reference_data_has_no_section(self):
        self.run_suite(reference=False)
        self.assertIsNone(self.held_out("grp.xml"))
        self.assertIsNone(self.held_out("summary.xml"))
        self.assertEqual({}, self.points())

    @unittest.skipIf(etree is None, "lxml is not installed")
    def test_the_report_validates_against_the_schema(self):
        self.run_suite()
        schema = etree.XMLSchema(etree.parse(
            str(HERE / "schema" / "autotest-results.xsd")))
        for name in ("grp.xml", "summary.xml"):
            schema.assertValid(etree.parse(str(self.output / name)))

    @unittest.skipIf(etree is None, "lxml is not installed")
    def test_the_html_report_shows_the_section_ahead_of_the_tests(self):
        self.run_suite()
        page = self.transform("grp.xml", "autotest-report-html.xslt").getroot()
        text = " ".join(page.itertext())
        self.assertIn(CLASSIFICATION, " ".join(
            page.xpath('//table[@class="meta-table"]')[0].itertext()))
        self.assertIn(HELD_OUT, text)
        self.assertLess(text.index(TITLE), text.index("demo-fitted"))

        (table,) = page.xpath('//table[@class="data reference"]')
        rows = [[" ".join(" ".join(c.itertext()).split()) for c in tr]
                for tr in table.findall(".//tr")]
        self.assertEqual(["Figure", "Reference", "Checked as", "Model", "Error",
                          "Limit", "Evidence", "Result"], rows[0])
        # The figure cell names the row where the figure name is not the id.
        by_ref = {r[0].split()[-1]: r for r in rows[1:] if len(r) == 8}
        self.assertEqual(6, len(by_ref))
        self.assertEqual(["demo-second demo-held", "154.3 m/s", "300 kt",
                          "302 kt", "+2 kt (+0.7%)", "+/- 3 kt",
                          "held out Tests the second setting", "pass"],
                         by_ref["demo-held"])
        self.assertEqual("demo-late", by_ref["demo-late"][0])
        self.assertEqual("within limit, fitted", by_ref["demo-fitted"][7])
        self.assertEqual("not met, declared Model law differs at part power",
                         by_ref["demo-declared"][7])
        self.assertEqual("not met", by_ref["demo-beyond"][7])
        (fitted,) = [tr for tr in table.findall(".//tr")
                     if "within limit, fitted" in "".join(tr.itertext())]
        self.assertEqual("", fitted.findall("td")[7].get("class", "").strip())
        # Held-out rows, then fitted rows under their own heading.
        first = [r[0].split()[-1] if len(r) == 8 else r[0] for r in rows[1:]]
        heading = first.index("Fitted: the model was tuned to these figures, "
                              "so they are not independent evidence")
        self.assertEqual(["demo-held", "demo-declared", "demo-beyond",
                          "demo-late"], first[:heading])
        self.assertEqual(["demo-fitted", "demo-fitted-short"],
                         first[heading + 1:])

        cards = page.xpath('//div[@class="test-card"]')
        order = list(page.iter())
        self.assertLess(order.index(table), order.index(cards[0]))

    @unittest.skipIf(etree is None, "lxml is not installed")
    def test_the_pdf_report_shows_the_section_ahead_of_the_tests(self):
        self.run_suite()
        flow = self.transform("grp.xml", "autotest-report-fo.xslt").getroot()
        text = " ".join(" ".join(flow.itertext()).split())
        for expected in (CLASSIFICATION, HELD_OUT, "within limit, fitted",
                         "not met, declared", "so they are not independent",
                         "Model law differs at part power", "+2 kt (+0.7%)",
                         "+/- 3 kt", "154.3 m/s", "Checked as"):
            self.assertIn(expected, text)
        self.assertLess(text.index("Test Summary"), text.index(TITLE))
        self.assertLess(text.index("demo-fitted-short"),
                        text.index("Check Events"))

    @unittest.skipIf(etree is None, "lxml is not installed")
    def test_the_summary_page_shows_the_stamp_and_the_count(self):
        self.run_suite()
        page = str(self.transform("summary.xml", "autotest-summary-html.xslt"))
        self.assertIn(CLASSIFICATION, page)
        self.assertIn(HELD_OUT, page)


if __name__ == "__main__":
    unittest.main()
