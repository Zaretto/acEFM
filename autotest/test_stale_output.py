"""Unit tests for the removal of previous output files by run_validation.py.

The output files a test names are deleted before the test runs, so that a run
which produces nothing cannot have an earlier file compared or promoted in its
place. JSBSim is replaced by a stand-in that creates no files.

Run with: python -m unittest test_stale_output
"""

import contextlib
import io
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import run_validation as rv  # noqa: E402

AUTOTEST_XML = textwrap.dedent("""\
    <?xml version="1.0"?>
    <autotest-suite aircraft="X">
      <test-group name="g">
        <test name="t1" script="g/t1.xml">
          <output-file name="autotest/output/t1.csv" baseline="t1_ref.csv"/>
          <output-file name="autotest/output/t1_b.csv" baseline="t1_b_ref.csv"/>
        </test>
        <test name="t2" script="g/t2.xml">
          <output-file name="autotest/output/t2.csv" baseline="t2_ref.csv"/>
        </test>
      </test-group>
    </autotest-suite>
    """)

TOLERANCES_XML = textwrap.dedent("""\
    <?xml version="1.0"?>
    <validation-tolerances/>
    """)

SCRIPT_XML = textwrap.dedent("""\
    <?xml version="1.0"?>
    <runscript name="s"/>
    """)

OUTPUTS = ("t1.csv", "t1_b.csv", "t2.csv")


class StaleOutputTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        autotest = self.root / "autotest"
        self.output = autotest / "output"
        self.recordings = autotest / "validation-package"
        for folder in (self.output, self.recordings, autotest / "g"):
            folder.mkdir(parents=True)
        (autotest / "autotest.xml").write_text(AUTOTEST_XML, encoding="utf-8")
        (self.recordings / "tolerances.xml").write_text(
            TOLERANCES_XML, encoding="utf-8")
        for name in ("t1.xml", "t2.xml"):
            (autotest / "g" / name).write_text(SCRIPT_XML, encoding="utf-8")
        for name in OUTPUTS:
            (self.output / name).write_text("Time,v\n0,1\n", encoding="utf-8")
        self.log = self.output / "t1.log"
        self.log.write_text("log", encoding="utf-8")
        # Output files present at each JSBSim invocation, in order.
        self.seen = []

    def failing_jsbsim(self, *args, **kwargs):
        self.seen.append({n for n in OUTPUTS if (self.output / n).exists()})
        return 2, "", "load error"

    def run_main(self, *extra):
        argv = ["run_validation.py", "--aircraft", str(self.root)] + list(extra)
        with mock.patch.object(sys, "argv", argv), \
                mock.patch.object(rv, "resolve_jsbsim_exe",
                                  return_value=Path("JSBSim.exe")), \
                mock.patch.object(rv, "run_test",
                                  side_effect=self.failing_jsbsim), \
                mock.patch.object(rv, "generate_plots", return_value={}), \
                mock.patch.object(rv, "generate_xml_report", return_value=[]), \
                mock.patch.object(rv, "generate_xml_summary",
                                  return_value=None), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            try:
                rv.main()
            except SystemExit:
                pass

    def test_outputs_of_a_test_are_gone_when_jsbsim_starts(self):
        self.run_main()
        self.assertEqual([{"t2.csv"}, set()], self.seen)

    def test_only_the_selected_tests_outputs_are_deleted(self):
        self.run_main("t2")
        self.assertEqual([{"t1.csv", "t1_b.csv"}], self.seen)
        self.assertTrue((self.output / "t1.csv").exists())

    def test_promote_takes_nothing_from_a_run_that_writes_nothing(self):
        self.run_main("--promote")
        self.assertEqual([], sorted(p.name for p in self.recordings.glob("*.csv")))

    def test_outputs_are_deleted_when_the_script_cannot_be_read(self):
        (self.root / "autotest" / "g" / "t1.xml").write_text(
            "<runscript", encoding="utf-8")
        self.run_main("t1", "--promote")
        self.assertEqual([], self.seen)
        self.assertEqual([], sorted(p.name for p in self.recordings.glob("*.csv")))

    def test_an_absent_output_is_not_an_error(self):
        for name in OUTPUTS:
            (self.output / name).unlink()
        self.run_main()
        self.assertEqual([set(), set()], self.seen)

    def test_old_plots_of_the_selected_tests_are_deleted(self):
        plots = [self.output / name for name in
                 ("t1_ref_comparison.png", "t1_b_ref_comparison.png",
                  "t2_ref_comparison.png")]
        for plot in plots:
            plot.write_bytes(b"old")
        self.run_main("t1")
        self.assertEqual([False, False, True], [p.exists() for p in plots])

    def test_logs_are_kept(self):
        self.run_main()
        self.assertTrue(self.log.exists())


if __name__ == "__main__":
    unittest.main()
