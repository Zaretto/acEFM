"""Unit tests for the shaded tolerance band of the comparison plots.

The band on each panel shows the tolerance resolved for that column: the
JSBSim prefix is stripped before lookup, a per-property entry takes priority
over the per-test default, and the half-width is constant along a column: the
wider of tol_abs and tol_rel * max |recording value|, as the comparison applies
them.

Run with: python -m unittest test_plot_tolerance
"""

import contextlib
import io
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import run_validation as rv  # noqa: E402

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
          <default tol_abs="0.2" tol_rel="0"/>
          <property name="h-sl-ft" tol_abs="80"/>
          <property name="both" tol_abs="5" tol_rel="0.1"/>
          <property name="rel" tol_rel="0.1"/>
          <property name="bare"/>
        </output-file>
      </test>
    </validation-tolerances>
    """)

COLUMNS = ["/fdm/jsbsim/h-sl-ft", "/fdm/jsbsim/both", "rel", "bare", "other"]
# One row per sample time; every column carries the same value.
VALUES = [-200.0, 10.0, 1000.0]


def make_aircraft(root, tolerances_xml=TOLERANCES_XML, columns=COLUMNS):
    """Create a one-test aircraft folder and return its test list."""
    autotest = Path(root) / "autotest"
    (autotest / "output").mkdir(parents=True)
    (autotest / "validation-package").mkdir()
    config = autotest / "autotest.xml"
    tolerances = autotest / "validation-package" / "tolerances.xml"
    config.write_text(AUTOTEST_XML)
    tolerances.write_text(tolerances_xml)
    rows = ["Time," + ",".join(columns)]
    rows += [f"{t}," + ",".join([str(v)] * len(columns))
             for t, v in enumerate(VALUES)]
    csv = "\n".join(rows) + "\n"
    (autotest / "output" / "t1.csv").write_text(csv)
    (autotest / "validation-package" / "t1_ref.csv").write_text(csv)

    _, tests, _, _ = rv.parse_autotest_config(config, tolerances)
    return tests


def band_half_widths(axes):
    """Return the half-width of the shaded band at each sample time."""
    (band,) = axes.collections
    vertices = band.get_paths()[0].vertices
    widths = []
    for t in range(len(VALUES)):
        ys = vertices[np.isclose(vertices[:, 0], t), 1]
        widths.append((ys.max() - ys.min()) / 2)
    return widths


class PlotBand(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from matplotlib.figure import Figure

        cls.panels = {}

        def capture(figure, *args, **kwargs):
            for axes in figure.axes:
                title = axes.get_title(loc="left")
                if title:
                    cls.panels[title] = axes

        with tempfile.TemporaryDirectory() as root:
            tests = make_aircraft(root)
            with mock.patch.object(Figure, "savefig", capture), \
                    contextlib.redirect_stdout(io.StringIO()):
                rv.generate_plots(root, tests, [])

    def assert_band(self, title, expected):
        np.testing.assert_allclose(
            band_half_widths(self.panels[title]), expected)

    def test_prefixed_column_uses_its_property_tolerance(self):
        self.assert_band("h-sl-ft", [80, 80, 80])

    def test_wider_of_absolute_and_relative_to_the_column_maximum(self):
        self.assert_band("both", [100, 100, 100])

    def test_relative_only(self):
        self.assert_band("rel", [100, 100, 100])

    def test_entry_without_values_shows_the_test_default(self):
        self.assert_band("bare", [0.2, 0.2, 0.2])

    def test_column_without_an_entry_shows_the_test_default(self):
        self.assert_band("other", [0.2, 0.2, 0.2])


class GetTolerance(unittest.TestCase):
    def test_returns_the_pair_for_a_prefixed_column(self):
        with tempfile.TemporaryDirectory() as root:
            of_spec = make_aircraft(root)[0].output_files[0]
        self.assertEqual(
            rv.get_tolerance("/fdm/jsbsim/both", of_spec), (5.0, 0.1))
        self.assertEqual(rv.get_tolerance("h-sl-ft", of_spec), (80.0, None))

    def test_returns_none_pair_without_any_tolerance(self):
        of_spec = rv.OutputFileSpec("o.csv", "r.csv")
        self.assertEqual(rv.get_tolerance("v", of_spec), (None, None))


INDEXED_TOLERANCES_XML = textwrap.dedent("""\
    <?xml version="1.0"?>
    <validation-tolerances>
      <test name="t1">
        <output-file name="autotest/output/t1.csv" baseline="t1_ref.csv">
          <default tol_abs="0.2" tol_rel="0"/>
          <property name="unit[0]/flow" tol_abs="7"/>
          <property name="unit[1]/flow" tol_abs="9"/>
          <property name="pump/rate" tol_abs="4"/>
        </output-file>
      </test>
    </validation-tolerances>
    """)


class ZeroIndex(unittest.TestCase):
    """An index of [0] and no index name the same property.

    JSBSim writes the output column of element 0 without an index, whichever
    way the script and the tolerances spell it.
    """

    def test_a_tolerance_entry_applies_with_or_without_the_index(self):
        with tempfile.TemporaryDirectory() as root:
            of_spec = make_aircraft(
                root, INDEXED_TOLERANCES_XML)[0].output_files[0]
        for column, expected in (("/fdm/jsbsim/unit/flow", 7.0),
                                 ("/fdm/jsbsim/unit[1]/flow", 9.0),
                                 ("pump[0]/rate", 4.0),
                                 ("pump[1]/rate", 0.2)):
            self.assertEqual(expected,
                             rv.get_tolerance(column, of_spec)[0], column)

    def test_a_failed_check_marks_the_panel_of_element_0(self):
        from matplotlib.figure import Figure

        titles = []

        def capture(figure, *args, **kwargs):
            titles.extend(a.get_title(loc="left") for a in figure.axes)

        columns = ["/fdm/jsbsim/unit/flow", "/fdm/jsbsim/unit[1]/flow",
                   "/fdm/jsbsim/pump[0]/rate"]
        with tempfile.TemporaryDirectory() as root:
            tests = make_aircraft(root, INDEXED_TOLERANCES_XML, columns)
            result = rv.TestResult(tests[0])
            result.check_results = [
                rv.CheckResult(prop, 2.0, 1.0, 0.1, False, time=1.0)
                for prop in ("unit[0]/flow", "unit[1]/flow", "pump/rate")]
            with mock.patch.object(Figure, "savefig", capture), \
                    contextlib.redirect_stdout(io.StringIO()):
                rv.generate_plots(root, tests, [result])
        self.assertEqual(["unit/flow [CHECK FAIL]",
                          "unit[1]/flow [CHECK FAIL]",
                          "pump[0]/rate [CHECK FAIL]"], titles)


if __name__ == "__main__":
    unittest.main()
