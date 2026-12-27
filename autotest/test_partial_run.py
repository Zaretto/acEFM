"""Unit tests for the reports of a run that fails or covers part of a group.

A run in which tests error still writes its XML reports, so that no earlier
report is left standing for them. A report that covers only some of the tests
of its group says so. JSBSim is replaced by a stand-in.

Run with: python -m unittest test_partial_run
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

NS = {"at": rv._NS}

AUTOTEST_XML = textwrap.dedent("""\
    <autotest-suite aircraft="X">
      <test-group name="grp">
        <test name="demo-one" script="grp/demo.xml"/>
        <test name="demo-two" script="grp/demo.xml"/>
        <test name="demo-three" script="grp/demo.xml"/>
      </test-group>
      <test-group name="other">
        <test name="other-one" script="other/demo.xml"/>
      </test-group>
    </autotest-suite>
    """)

PARTIAL = "Partial run: 1 of 3 tests of this group"
GOOD = (0, "", "")
BROKEN = (2, "", "load error")


class PartialRunTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        autotest = self.root / "autotest"
        self.output = autotest / "output"
        for folder in ("validation-package", "output", "grp", "other"):
            (autotest / folder).mkdir(parents=True)
        (autotest / "validation-package" / "tolerances.xml").write_text(
            "<validation-tolerances/>")
        (autotest / "autotest.xml").write_text(AUTOTEST_XML)
        for folder in ("grp", "other"):
            (autotest / folder / "demo.xml").write_text("<runscript/>")

    def run_main(self, *args, outcome=GOOD):
        argv = ["run_validation.py", "--aircraft", str(self.root), *args]
        with mock.patch.object(sys, "argv", argv), \
                mock.patch.object(rv, "resolve_jsbsim_exe",
                                  return_value=Path("JSBSim.exe")), \
                mock.patch.object(rv, "run_test", return_value=outcome), \
                mock.patch.object(rv, "generate_plots", return_value={}), \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as exit_info:
                rv.main()
        return exit_info.exception.code

    def report(self, name="grp.xml"):
        return ET.parse(self.output / name).getroot()

    def statuses(self, name="grp.xml"):
        return [r.get("status")
                for r in self.report(name).findall("at:test/at:result", NS)]

    def partial(self, name="grp.xml"):
        return self.report(name).findtext("at:metadata/at:partial-run",
                                          namespaces=NS)

    def test_the_report_is_written_when_every_test_errors(self):
        self.run_main()
        self.assertEqual(2, self.run_main(outcome=BROKEN))
        self.assertEqual(["error"] * 3, self.statuses())
        self.assertEqual(["error"], self.statuses("other.xml"))
        self.assertEqual("4", self.report("summary.xml").find(
            "at:summary", NS).get("errors"))

    def test_a_named_test_that_errors_replaces_the_old_report(self):
        self.run_main()
        self.run_main("demo-one", outcome=BROKEN)
        self.assertEqual(["error"], self.statuses())

    def test_a_named_run_says_how_much_of_the_group_it_holds(self):
        self.run_main("demo-one")
        self.assertEqual(PARTIAL, self.partial())

    def test_a_complete_group_run_says_nothing(self):
        for args in ((), ("grp",)):
            with self.subTest(args=args):
                self.run_main(*args)
                self.assertIsNone(self.partial())

    @unittest.skipIf(etree is None, "lxml is not installed")
    def test_the_line_is_in_the_html_and_pdf_pages(self):
        for args, shown in ((("demo-one",), True), ((), False)):
            self.run_main(*args)
            for name in ("autotest-report-html.xslt",
                         "autotest-report-fo.xslt"):
                xslt = etree.XSLT(etree.parse(str(HERE / "schema" / name)))
                page = xslt(etree.parse(str(self.output / "grp.xml"))).getroot()
                text = " ".join(" ".join(page.itertext()).split())
                self.assertEqual(shown, PARTIAL in text, name)
                self.assertEqual(shown, "Partial run" in text, name)

    @unittest.skipIf(etree is None, "lxml is not installed")
    def test_the_reports_validate_against_the_schema(self):
        schema = etree.XMLSchema(etree.parse(
            str(HERE / "schema" / "autotest-results.xsd")))
        self.run_main("demo-one", outcome=BROKEN)
        schema.assertValid(etree.parse(str(self.output / "grp.xml")))


if __name__ == "__main__":
    unittest.main()
