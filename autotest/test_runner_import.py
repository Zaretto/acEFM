"""Unit tests for loading run_validation.py by its path.

Another script can load the runner with importlib from any directory, without
the runner's directory on sys.path.

Run with: python -m unittest test_runner_import
"""

import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

RUNNER = Path(__file__).resolve().parent / "run_validation.py"

LOADER = textwrap.dedent("""\
    import importlib.util
    import sys
    from pathlib import Path

    path = sys.argv[1]
    here = str(Path(path).parent)
    if len(sys.argv) > 2:
        sys.path.insert(0, here)
    spec = importlib.util.spec_from_file_location("run_validation", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    print(sys.path.count(here))
    """)


class LoadByPathTest(unittest.TestCase):
    def load(self, *extra):
        with tempfile.TemporaryDirectory() as elsewhere:
            done = subprocess.run(
                [sys.executable, "-B", "-c", LOADER, str(RUNNER), *extra],
                cwd=elsewhere, capture_output=True, text=True)
        self.assertEqual(0, done.returncode, done.stderr)
        return done.stdout.strip()

    def test_the_runner_loads_from_another_directory(self):
        self.assertEqual("1", self.load())

    def test_the_path_entry_is_not_duplicated(self):
        self.assertEqual("1", self.load("already-on-path"))


if __name__ == "__main__":
    unittest.main()
