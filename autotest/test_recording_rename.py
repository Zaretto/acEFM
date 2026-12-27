"""Unit tests for the wording of run_validation.py output.

The data an output CSV is compared against is called a "recording" in console
messages, plot captions, the text report, the XML report and its stylesheets.
The input attribute that names the file is baseline="..." on <output-file>,
which existing test configurations rely on.

Run with: python -m unittest test_recording_rename
"""

import ast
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

SCHEMA = HERE / "schema"
NS = {"at": rv._NS}

AUTOTEST_XML = textwrap.dedent("""\
    <?xml version="1.0"?>
    <autotest-suite aircraft="X">
      <test-group name="g">
        <test name="t1" script="g/t1.xml">
          <description>d</description>
          <output-file name="autotest/output/t1.csv" baseline="t1_ref.csv"/>
        </test>
      </test-group>
    </autotest-suite>
    """)

TOLERANCES_XML = textwrap.dedent("""\
    <?xml version="1.0"?>
    <validation-tolerances>
      <test name="t1">
        <output-file name="autotest/output/t1.csv" baseline="t1_ref.csv">
          <property name="v" tol_abs="0.5"/>
        </output-file>
      </test>
    </validation-tolerances>
    """)


def make_aircraft(root):
    """Create a one-test aircraft folder and return (tests, test_results)."""
    autotest = Path(root) / "autotest"
    (autotest / "output").mkdir(parents=True)
    (autotest / "validation-package").mkdir()
    config = autotest / "autotest.xml"
    tolerances = autotest / "validation-package" / "tolerances.xml"
    config.write_text(AUTOTEST_XML)
    tolerances.write_text(TOLERANCES_XML)
    (autotest / "output" / "t1.csv").write_text("Time,v\n0,1.0\n1,2.0\n")
    (autotest / "validation-package" / "t1_ref.csv").write_text(
        "Time,v\n0,1.0\n1,4.0\n")

    _, tests, _, _ = rv.parse_autotest_config(config, tolerances)
    of_spec = tests[0].output_files[0]
    result = rv.TestResult(tests[0])
    result.property_results = rv.compare_csv(
        autotest / "output" / "t1.csv",
        autotest / "validation-package" / "t1_ref.csv",
        of_spec)
    return tests, [result]


class InputSyntax(unittest.TestCase):
    def test_baseline_attribute_names_the_comparison_file(self):
        with tempfile.TemporaryDirectory() as root:
            tests, _ = make_aircraft(root)
        of_spec = tests[0].output_files[0]
        self.assertEqual(of_spec.recording_name, "t1_ref.csv")
        self.assertEqual(of_spec.get_tolerance("v").tol_abs, 0.5)


class Wording(unittest.TestCase):
    def test_no_string_in_the_runner_uses_the_old_word(self):
        source = (HERE / "run_validation.py").read_text(encoding="utf-8")
        offending = [
            node.value for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
            and "baseline" in node.value.lower() and node.value != "baseline"
        ]
        self.assertEqual(offending, [])

    def test_no_stylesheet_or_schema_uses_the_old_word(self):
        for path in sorted(SCHEMA.iterdir()):
            with self.subTest(path.name):
                lines = path.read_text(encoding="utf-8").splitlines()
                self.assertEqual(
                    [ln.strip() for ln in lines if "baseline" in ln.lower()], [])

    def test_text_report_column_header(self):
        with tempfile.TemporaryDirectory() as root:
            _, results = make_aircraft(root)
        self.assertIn("Recording", rv.format_report(results, "X"))

    def test_plot_legend(self):
        from matplotlib.figure import Figure

        labels = []

        def capture(figure, *args, **kwargs):
            for axes in figure.axes:
                if axes.get_legend():
                    labels.extend(
                        t.get_text() for t in axes.get_legend().get_texts())

        with tempfile.TemporaryDirectory() as root:
            tests, results = make_aircraft(root)
            with mock.patch.object(Figure, "savefig", capture), \
                    contextlib.redirect_stdout(io.StringIO()):
                rv.generate_plots(root, tests, results)
        self.assertIn("Recording", labels)
        self.assertNotIn("Baseline", labels)


class XmlReport(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        tests, results = make_aircraft(tmp.name)
        with contextlib.redirect_stdout(io.StringIO()):
            written = rv.generate_xml_report(tmp.name, tests, results, {})
        self.report = written["g"]

    def test_property_carries_the_recorded_value(self):
        prop = ET.parse(self.report).getroot().find(".//at:property", NS)
        self.assertEqual(prop.get("recording-at-max"), "4")

    @unittest.skipIf(etree is None, "lxml not installed")
    def test_report_validates_against_the_schema(self):
        schema = etree.XMLSchema(
            etree.parse(str(SCHEMA / "autotest-results.xsd")))
        schema.assertValid(etree.parse(str(self.report)))

    @unittest.skipIf(etree is None, "lxml not installed")
    def test_stylesheets_show_the_header_and_value(self):
        document = etree.parse(str(self.report))
        for name in ("autotest-report-html.xslt", "autotest-report-fo.xslt"):
            with self.subTest(name):
                transform = etree.XSLT(etree.parse(str(SCHEMA / name)))
                texts = [t.strip() for t in transform(document).getroot().itertext()]
                self.assertIn("Recording", texts)
                self.assertIn("4", texts)


if __name__ == "__main__":
    unittest.main()
