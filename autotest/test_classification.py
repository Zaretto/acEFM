"""Unit tests for the classification stamp on run_validation.py output.

The stamp is selected per test group: the classification attribute of the
<test-group>, else the <classification> of its test-definition.xml, else the
classification attribute of <autotest-suite>, else the built-in default. It
appears in the XML report of each group, the XML summary and its stylesheet,
the console heading and the text report. JSBSim is replaced by a stand-in.

Run with: python -m unittest test_classification
"""

import contextlib
import io
import sys
import tempfile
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

NS = {"at": rv._NS}
DEFAULT = "UNCLASSIFIED -- For Simulation Use Only"
ROOT = "Example Restricted"
GROUP = "Internal Only"


def attr(value):
    return "" if value is None else f' classification="{value}"'


class ResolveClassificationTest(unittest.TestCase):
    def resolve(self, group, suite):
        return rv.resolve_classification(
            ET.fromstring(f"<test-group{attr(group)}/>"),
            ET.fromstring(f"<autotest-suite{attr(suite)}/>"), "D")

    def test_group_then_suite_then_default(self):
        self.assertEqual("G", self.resolve("G", "S"))
        self.assertEqual("S", self.resolve(None, "S"))
        self.assertEqual("D", self.resolve(None, None))

    def test_an_empty_attribute_is_unset(self):
        self.assertEqual("S", self.resolve("", "S"))
        self.assertEqual("D", self.resolve("", ""))


class ReportStampTest(unittest.TestCase):
    def run_aircraft(self, root_value, groups, definitions=None):
        """Run main() on an aircraft and keep its output.

        groups is a list of (test-group name, script directory, value);
        definitions maps a script directory to a test-definition.xml value.
        """
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        autotest = root / "autotest"
        (autotest / "validation-package").mkdir(parents=True)
        (autotest / "validation-package" / "tolerances.xml").write_text(
            "<validation-tolerances/>")
        body = []
        for index, (name, folder, value) in enumerate(groups):
            (autotest / folder).mkdir(exist_ok=True)
            (autotest / folder / f"t{index}.xml").write_text("<runscript/>")
            body.append(
                f'<test-group name="{name}"{attr(value)}>'
                f'<test name="t{index}" script="{folder}/t{index}.xml"/>'
                "</test-group>")
        for folder, value in (definitions or {}).items():
            (autotest / folder / "test-definition.xml").write_text(
                f"<d><classification>{value}</classification></d>")
        (autotest / "autotest.xml").write_text(
            f'<autotest-suite aircraft="X"{attr(root_value)}>'
            + "".join(body) + "</autotest-suite>")

        stdout = io.StringIO()
        argv = ["run_validation.py", "--aircraft", str(root)]
        with mock.patch.object(sys, "argv", argv), \
                mock.patch.object(rv, "resolve_jsbsim_exe",
                                  return_value=Path("JSBSim.exe")), \
                mock.patch.object(rv, "run_test", return_value=(0, "", "")), \
                mock.patch.object(rv, "generate_plots", return_value={}), \
                contextlib.redirect_stdout(stdout):
            with self.assertRaises(SystemExit) as exit_info:
                rv.main()
        self.assertEqual(0, exit_info.exception.code)
        self.output = autotest / "output"
        self.console = stdout.getvalue()
        (report,) = self.output.glob("validation_report_*.txt")
        self.text = report.read_text()

    def stamp(self, name):
        root = ET.parse(self.output / f"{name}.xml").getroot()
        return root.findtext("at:metadata/at:classification", namespaces=NS)

    def assert_heading(self, value):
        line = f"Classification: {value}"
        self.assertIn(line, self.console.splitlines())
        self.assertIn(line, self.text.splitlines())

    def test_no_classification_gives_the_default(self):
        self.run_aircraft(None, [("a", "a", None), ("b", "b", None)])
        for name in ("a", "b", "summary"):
            self.assertEqual(DEFAULT, self.stamp(name), name)
        self.assert_heading(DEFAULT)

    def test_the_root_value_is_on_every_report(self):
        self.run_aircraft(ROOT, [("a", "a", None), ("b", "b", None)])
        for name in ("a", "b", "summary"):
            self.assertEqual(ROOT, self.stamp(name), name)
        self.assert_heading(ROOT)

    def test_a_group_value_applies_to_that_group_only(self):
        self.run_aircraft(ROOT, [("a", "a", None), ("b", "b", GROUP),
                                 ("c", "c", None)])
        self.assertEqual(ROOT, self.stamp("a"))
        self.assertEqual(GROUP, self.stamp("b"))
        self.assertEqual(ROOT, self.stamp("c"))
        # A document covering both carries both.
        self.assertEqual(f"{ROOT} / {GROUP}", self.stamp("summary"))
        self.assert_heading(f"{ROOT} / {GROUP}")

    def test_the_group_name_need_not_match_the_script_directory(self):
        self.run_aircraft(ROOT, [("Fuel System", "fuel", GROUP)])
        self.assertEqual(GROUP, self.stamp("fuel"))

    def test_a_report_shared_by_two_groups_carries_both_values(self):
        self.run_aircraft(ROOT, [("a", "shared", None),
                                 ("b", "shared", GROUP)])
        self.assertEqual(f"{ROOT} / {GROUP}", self.stamp("shared"))

    def test_test_definition_value_ranks_between_group_and_root(self):
        self.run_aircraft(ROOT, [("a", "a", None), ("b", "b", GROUP)],
                          definitions={"a": "Definition", "b": "Definition"})
        self.assertEqual("Definition", self.stamp("a"))
        self.assertEqual(GROUP, self.stamp("b"))

    @unittest.skipIf(etree is None, "lxml is not installed")
    def test_the_summary_page_shows_the_stamp(self):
        self.run_aircraft(ROOT, [("a", "a", None)])
        transform = etree.XSLT(etree.parse(
            str(HERE / "schema" / "autotest-summary-html.xslt")))
        page = str(transform(etree.parse(str(self.output / "summary.xml"))))
        self.assertIn(ROOT, page)


if __name__ == "__main__":
    unittest.main()
