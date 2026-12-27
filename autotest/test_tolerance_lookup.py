"""Unit tests for the order in which a column's tolerance is looked up.

A column is a JSBSim property written with its fdm/jsbsim/ prefix. An entry or
global rule written with or without the prefix applies to it, ahead of any
default.

Run with: python -m unittest test_tolerance_lookup
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_validation as rv  # noqa: E402

COLUMN = "/fdm/jsbsim/test/speed-kts"
FORMS = ("test/speed-kts", "/fdm/jsbsim/test/speed-kts",
         "fdm/jsbsim/test/speed-kts")


def spec(entry=None, rule=None, test_default=None, global_default=None):
    """Return an OutputFileSpec; entry and rule are (name, tol_abs)."""
    result = rv.OutputFileSpec("", "demo.csv")
    result.global_tolerances = rv.GlobalTolerances()
    if entry:
        result.properties[entry[0]] = rv.ToleranceSpec(entry[0], entry[1])
    if rule:
        result.global_tolerances.rules.append(
            (rule[0], rv.ToleranceSpec(rule[0], rule[1])))
    result.default_tol_abs = test_default
    result.global_tolerances.default_tol_abs = global_default
    return result


class ToleranceLookupTest(unittest.TestCase):
    def tol(self, tolerances):
        return rv.get_tolerance(COLUMN, tolerances)[0]

    def test_a_property_entry_applies_ahead_of_a_default(self):
        for name in FORMS:
            for default in ({"test_default": 9.0}, {"global_default": 9.0}):
                with self.subTest(name=name, default=default):
                    self.assertEqual(
                        2.0, self.tol(spec(entry=(name, 2.0), **default)))

    def test_a_global_rule_applies_ahead_of_a_default(self):
        for pattern in FORMS + ("/fdm/jsbsim/test/*",):
            with self.subTest(pattern=pattern):
                self.assertEqual(4.0, self.tol(spec(
                    rule=(pattern, 4.0), test_default=9.0,
                    global_default=8.0)))

    def test_a_property_entry_applies_ahead_of_a_global_rule(self):
        for name in FORMS:
            with self.subTest(name=name):
                self.assertEqual(2.0, self.tol(spec(
                    entry=(name, 2.0), rule=("test/*", 4.0))))

    def test_an_entry_with_the_prefix_applies_to_the_short_name(self):
        tolerances = spec(entry=(FORMS[1], 2.0), test_default=9.0)
        self.assertEqual(2.0, tolerances.get_tolerance(FORMS[0]).tol_abs)

    def test_the_defaults_come_last_the_test_one_first(self):
        self.assertEqual(9.0, self.tol(spec(
            entry=("test/other", 2.0), rule=("other/*", 4.0),
            test_default=9.0, global_default=8.0)))
        self.assertEqual(8.0, self.tol(spec(global_default=8.0)))


if __name__ == "__main__":
    unittest.main()
