#!/usr/bin/env python3
"""
aceFM QTG-Style Validation Runner

Runs JSBSim autotest scripts via JSBSim.exe, compares output CSVs against
recorded data in a validation package, and reports pass/fail per-property
using tolerances defined in validation-package/tolerances.xml.

Adapted from JSBSim's check_cases pattern (JSBSim_utils.py).

Requires autotest/autotest.xml (master config) and
autotest/validation-package/tolerances.xml in the aircraft mod directory.

Usage:
    # Run all tests (JSBSim.exe found via the build tree or PATH)
    python run_validation.py --aircraft path/to/AircraftMod

    # Run all tests with an explicit JSBSim.exe path
    python run_validation.py --jsbsim path/to/JSBSim.exe --aircraft path/to/AircraftMod

    # FlightGear path layout, or the bridge model set
    python run_validation.py --aircraft path/to/AircraftMod --mode fg
    python run_validation.py --aircraft path/to/AircraftMod --mode bridge

    # Run a specific test
    python run_validation.py --aircraft path/to/AircraftMod level_accel

    # Promote current output as the recording (after intentional model change)
    python run_validation.py --aircraft path/to/AircraftMod --promote level_accel

    # Promote every unprotected test that passed
    python run_validation.py --aircraft path/to/AircraftMod --promote

A test passes for promote when it ran to the end, every check event fired and
no check failed other than a declared deviation inside its bound; the
comparison with the recording plays no part. A test is protected when its data
source is neither predicted nor estimated, or when it has a marked check. A
protected test is promoted only when named exactly.
"""

import argparse
import fnmatch
import math
import os
import re
import shutil
import subprocess
import sys
from collections import Counter, OrderedDict
from datetime import datetime
from pathlib import Path
from xml.dom import minidom
from xml.etree import ElementTree as ET

import numpy as np
import pandas as pd

# The modules beside this file are importable when another script loads the
# runner by its path.
_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from reference_data import (ReferenceDataError, mark_check, read_reference_csv,
                            verify_reference_data)


_JSBSIM_PREFIXES = ("fdm/jsbsim/", "/fdm/jsbsim/")


def strip_jsbsim_prefix(name):
    """Strip the leading fdm/jsbsim/ prefix from a JSBSim property path."""
    for pfx in _JSBSIM_PREFIXES:
        if name.startswith(pfx):
            return name[len(pfx):]
    return name


def drop_zero_index(name):
    """Return a property name with every [0] index left out.

    JSBSim reads name[0] and name as one property and writes the output column
    of element 0 without an index, so names are compared in this form.
    """
    return name.replace("[0]", "")


class ToleranceSpec:
    """Tolerance specification for a single property."""

    def __init__(self, name, tol_abs=None, tol_rel=None):
        self.name = name
        self.tol_abs = float(tol_abs) if tol_abs is not None else None
        self.tol_rel = float(tol_rel) if tol_rel is not None else None


class GlobalTolerances:
    """Global tolerance rules parsed from <global-tolerances>."""

    def __init__(self):
        self.rules = []  # list of (pattern, ToleranceSpec)
        self.default_tol_abs = None
        self.default_tol_rel = None

    def match(self, prop_name, *other_forms):
        """Find the first global rule that matches any form of a property name."""
        for pattern, tol_spec in self.rules:
            if any(fnmatch.fnmatch(name, pattern)
                   for name in (prop_name, *other_forms)):
                return ToleranceSpec(prop_name, tol_spec.tol_abs, tol_spec.tol_rel)
        return None

    def get_default(self, prop_name):
        """Return the global default tolerance, if defined."""
        if self.default_tol_abs is not None or self.default_tol_rel is not None:
            return ToleranceSpec(prop_name, self.default_tol_abs, self.default_tol_rel)
        return None


class OutputFileSpec:
    """Specification for one output file comparison within a test."""

    def __init__(self, output_name, recording_name):
        self.output_name = output_name
        self.recording_name = recording_name
        self.properties = {}  # name -> ToleranceSpec
        self.default_tol_abs = None
        self.default_tol_rel = None
        self.global_tolerances = None  # GlobalTolerances reference

    def get_tolerance(self, prop_name):
        """Get tolerance for a property.

        Lookup order:
        1. Per-test <property> override (the same property; see
           drop_zero_index)
        2. Global tolerance rules (glob pattern match, first match wins)
        3. Per-test <default>
        4. Global <default>

        In steps 1 and 2 an entry or rule written with the fdm/jsbsim/ prefix
        applies as one written without it does. The name as given is preferred.
        """
        if prop_name in self.properties:
            return self.properties[prop_name]
        short = strip_jsbsim_prefix(prop_name)
        forms = [prop_name, short] + [pfx + short for pfx in _JSBSIM_PREFIXES]
        wanted = drop_zero_index(short)
        for name, spec in self.properties.items():
            if drop_zero_index(strip_jsbsim_prefix(name)) == wanted:
                return spec
        if self.global_tolerances:
            gt = self.global_tolerances.match(*forms)
            if gt:
                return gt
        if self.default_tol_abs is not None or self.default_tol_rel is not None:
            return ToleranceSpec(prop_name, self.default_tol_abs, self.default_tol_rel)
        if self.global_tolerances:
            gd = self.global_tolerances.get_default(prop_name)
            if gd:
                return gd
        return None


def get_tolerance(column_name, tolerances):
    """Return (tol_abs, tol_rel) for column_name, both numeric or None.

    tolerances is the OutputFileSpec of the file holding the column, and
    OutputFileSpec.get_tolerance gives the order of lookup. A property entry or
    global rule written with or without the fdm/jsbsim/ prefix applies.
    """
    spec = tolerances.get_tolerance(strip_jsbsim_prefix(column_name.strip()))
    if spec is None:
        return None, None
    return spec.tol_abs, spec.tol_rel


# Stamp for a test group that neither it, its test definition nor the suite
# classifies.
DEFAULT_CLASSIFICATION = "UNCLASSIFIED -- For Simulation Use Only"


def resolve_classification(group_elem, suite_elem, default):
    """Return the classification string: group's if set, else suite's, else default.

    Each element is read from its classification attribute. An empty attribute
    counts as not set, and either element may be None.
    """
    for elem in (group_elem, suite_elem):
        if elem is not None and elem.get("classification"):
            return elem.get("classification")
    return default


def combined_classification(test_specs):
    """Return the stamp for a document that covers several tests.

    Classification strings carry no ranking, so every distinct one is shown,
    in test order.
    """
    stamps = list(OrderedDict.fromkeys(t.classification for t in test_specs))
    return " / ".join(stamps) or DEFAULT_CLASSIFICATION


class TestSpec:
    """Specification for a single validation test."""

    def __init__(self, name, script, description=""):
        self.name = name
        self.script = script
        self.description = description
        self.data_source_level = ""
        self.classification = DEFAULT_CLASSIFICATION
        self.output_files = []  # list of OutputFileSpec


class ScriptCheckEvent:
    """An <event> in a runscript that carries <check> elements.

    A check only runs when the event's condition becomes true, so each of
    these is an expectation: the run must reach the condition, or the checks
    were never evaluated and a clean result means nothing.
    """

    def __init__(self, name, checks, repeating):
        self.name = name
        self.checks = checks          # number of <check> elements on the event
        self.repeating = repeating    # persistent or continuous: fires more than once


def parse_script_check_events(script_path):
    """List the check-bearing events of a runscript, in document order.

    Raises ValueError for a script whose check events cannot be matched to
    the EVENT lines JSBSim prints: an event without a name, or two check
    events with the same name.
    """
    root = ET.parse(script_path).getroot()
    run = root.find("run")
    events = []
    if run is None:
        return events
    seen = set()
    for ev in run.findall("event"):
        checks = len(ev.findall("check"))
        if checks == 0:
            continue
        name = ev.get("name") or ""
        if not name.strip():
            raise ValueError(f"{script_path}: an event with <check> elements has no name")
        if name in seen:
            raise ValueError(f"{script_path}: two events with <check> elements are both named '{name}'")
        seen.add(name)
        repeating = (ev.get("persistent", "").lower() == "true"
                     or ev.get("continuous", "").lower() == "true")
        events.append(ScriptCheckEvent(name, checks, repeating))
    return events


class PropertyResult:
    """Result of comparing a single property."""

    def __init__(self, name, max_delta, tol_abs, tol_rel, recording_at_max, passed):
        self.name = name
        self.max_delta = max_delta
        self.tol_abs = tol_abs
        self.tol_rel = tol_rel
        self.recording_at_max = recording_at_max
        self.passed = passed

    @property
    def pct_err(self):
        if self.recording_at_max and abs(self.recording_at_max) > 1e-12:
            return abs(self.max_delta / self.recording_at_max) * 100.0
        return None


class CheckResult:
    """Result of a single <check> evaluation from JSBSim stdout."""

    def __init__(self, property, actual, expected, tolerance, passed, message="",
                 time=None):
        self.property = property
        self.actual = actual
        self.expected = expected
        self.tolerance = tolerance
        self.passed = passed
        self.message = message
        self.time = time  # simulation time when the check was evaluated
        self.ref = None  # reference row id, for a marked check
        self.ref_source = ""
        self.evidence = None  # evidence of the reference row, when marked
        # False when a check without a ref in the same event failed or could
        # not be evaluated
        self.condition_met = True


class CheckEventResult:
    """Whether a check-bearing event of the script fired as expected."""

    def __init__(self, name, expected_checks, repeating, fired, passed, message=""):
        self.name = name
        self.expected_checks = expected_checks
        self.repeating = repeating
        self.fired = fired            # number of EVENT lines seen for this event
        self.passed = passed
        self.message = message


def match_check_events(expected, event_results):
    """Match the script's check events against the EVENT lines of a run.

    An event that never fired fails, because its checks were never evaluated.
    A one-shot event must fire exactly once; a persistent or continuous event
    at least once. Every firing must have evaluated the number of checks the
    script declares. A failed check inside the event is the check's own
    result and does not affect this.
    """
    results = []
    for ev in expected:
        firings = [er for er in event_results if er["name"] == ev.name]
        fired = len(firings)
        passed, message = True, ""
        if fired == 0:
            passed = False
            message = f"never fired ({ev.checks} checks not executed)"
        elif not ev.repeating and fired != 1:
            passed = False
            message = f"fired {fired} times, expected once"
        else:
            wrong = [f for f in firings if f.get("total") != ev.checks]
            if wrong:
                passed = False
                message = f"evaluated {wrong[0].get('total')} of {ev.checks} checks"
        results.append(CheckEventResult(ev.name, ev.checks, ev.repeating, fired, passed, message))
    return results


class TestResult:
    """Result of running and validating a single test."""

    def __init__(self, test_spec):
        self.test_spec = test_spec
        self.property_results = []
        self.check_results = []  # list of CheckResult from <check> elements
        self.unevaluated = []  # ref ids of marked checks with no readable result
        self.check_event_results = []  # list of CheckEventResult, one per check event
        self.run_return_code = 0  # TestPlane.exe return code (0=pass, 1=check-fail)
        self.run_error = None
        self.stdout = ""

    @property
    def passed(self):
        if self.run_error:
            return False
        csv_ok = all(pr.passed for pr in self.property_results)
        check_ok = all(cr.passed for cr in self.check_results)
        events_ok = all(cer.passed for cer in self.check_event_results)
        rc_ok = self.run_return_code == 0
        return csv_ok and check_ok and events_ok and rc_ok

    @property
    def num_passed(self):
        return sum(1 for pr in self.property_results if pr.passed)

    @property
    def num_failed(self):
        return sum(1 for pr in self.property_results if not pr.passed)

    @property
    def num_total(self):
        return len(self.property_results)

    @property
    def failures(self):
        return [pr for pr in self.property_results if not pr.passed]

    @property
    def num_check_events_fired(self):
        return sum(1 for cer in self.check_event_results if cer.fired > 0)

    @property
    def unfired_check_events(self):
        return [cer for cer in self.check_event_results if not cer.passed]


def parse_tolerances(tolerances_path):
    """Parse validation-package/tolerances.xml — tolerances only.

    Returns (GlobalTolerances, dict of per-test tolerance overrides).
    The per-test dict maps test_name -> {recording_name -> OutputFileSpec}.
    """
    tree = ET.parse(tolerances_path)
    root = tree.getroot()

    # Parse <global-tolerances> section
    global_tols = None
    gt_elem = root.find("global-tolerances")
    if gt_elem is not None:
        global_tols = GlobalTolerances()
        for tol_elem in gt_elem.findall("tolerance"):
            pattern = tol_elem.get("match")
            tol = ToleranceSpec(
                pattern,
                tol_abs=tol_elem.get("tol_abs"),
                tol_rel=tol_elem.get("tol_rel"),
            )
            global_tols.rules.append((pattern, tol))
        gt_default = gt_elem.find("default")
        if gt_default is not None:
            global_tols.default_tol_abs = float(gt_default.get("tol_abs", "1e-3"))
            global_tols.default_tol_rel = float(gt_default.get("tol_rel", "0.01"))

    # Parse per-test tolerance overrides
    per_test_overrides = {}
    for test_elem in root.findall("test"):
        name = test_elem.get("name")
        overrides = {}
        for of_elem in test_elem.findall("output-file"):
            recording_name = of_elem.get("baseline")
            of_spec = OutputFileSpec("", recording_name)
            of_spec.global_tolerances = global_tols

            for prop_elem in of_elem.findall("property"):
                prop_name = prop_elem.get("name")
                tol = ToleranceSpec(
                    prop_name,
                    tol_abs=prop_elem.get("tol_abs"),
                    tol_rel=prop_elem.get("tol_rel"),
                )
                of_spec.properties[prop_name] = tol

            default_elem = of_elem.find("default")
            if default_elem is not None:
                of_spec.default_tol_abs = float(default_elem.get("tol_abs", "1e-3"))
                of_spec.default_tol_rel = float(default_elem.get("tol_rel", "0.01"))

            overrides[recording_name] = of_spec
        if overrides:
            per_test_overrides[name] = overrides

    return global_tols, per_test_overrides


def read_reference_marks(autotest_xml_path, tests):
    """Verify the marked checks against the reference file of autotest.xml.

    <reference-data file="..." cutoff="YYYY-MM-DD"/> on the root names the
    file, relative to the autotest directory. Returns the marks of
    verify_reference_data, keyed by the script path of TestSpec, or {} when
    autotest.xml has no <reference-data>. Raises ReferenceDataError.
    """
    elem = ET.parse(autotest_xml_path).getroot().find("reference-data")
    if elem is None:
        return {}
    autotest_dir = Path(autotest_xml_path).parent
    if not elem.get("file"):
        raise ReferenceDataError("<reference-data> has no file attribute")
    scripts = {autotest_dir / t.script: t.script for t in tests}
    marks = verify_reference_data(
        autotest_dir / elem.get("file"), elem.get("cutoff"),
        [(t.name, autotest_dir / t.script) for t in tests])
    return {scripts[path]: checks for path, checks in marks.items()}


def read_reference_rows(autotest_xml_path):
    """Return {id: Row} for the reference file of autotest.xml, or {}."""
    elem = ET.parse(autotest_xml_path).getroot().find("reference-data")
    if elem is None:
        return {}
    return read_reference_csv(Path(autotest_xml_path).parent / elem.get("file"))


def parse_autotest_config(autotest_xml_path, tolerances_path):
    """Parse autotest.xml master config and return (paths_dict, list of TestSpec).

    Merges tolerance overrides from tolerances.xml into the test specs.
    Also parses test-definition.xml metadata for each group.
    """
    tree = ET.parse(autotest_xml_path)
    root = tree.getroot()
    autotest_dir = Path(autotest_xml_path).parent

    # Suite-level attributes (from <autotest-suite aircraft="..." company="..." logo="...">)
    suite_aircraft = root.get("aircraft", "")
    suite_metadata = {}
    if root.get("company"):
        suite_metadata["company"] = root.get("company")
    if root.get("logo"):
        suite_metadata["logo"] = root.get("logo")

    # Parse <paths>
    paths = {}
    paths_elem = root.find("paths")
    if paths_elem is not None:
        for child in paths_elem:
            paths[child.tag] = child.text.strip() if child.text else ""

    # Parse tolerances
    global_tols, per_test_overrides = parse_tolerances(tolerances_path)

    # Parse test-definition.xml metadata per group
    group_metadata = {}

    tests = []
    for group_elem in root.findall("test-group"):
        group_name = group_elem.get("name", "")
        definition_path = group_elem.get("definition", "")

        # Load group metadata from test-definition.xml
        definition_meta = {}
        if definition_path:
            td_path = autotest_dir / definition_path
            if td_path.exists():
                try:
                    td_tree = ET.parse(td_path)
                    td_root = td_tree.getroot()
                    meta = {}
                    for field in _TEST_DEF_FIELDS:
                        elem = td_root.find(field)
                        if elem is not None and elem.text:
                            meta[field] = elem.text.strip()
                    # Inject suite-level aircraft name if not in definition
                    if "aircraft" not in meta and suite_aircraft:
                        meta["aircraft"] = suite_aircraft
                    # Rewrite doc_number prefix from TN- to TR-
                    if "doc_number" in meta:
                        dn = meta["doc_number"]
                        if dn.startswith("TN-") or dn.startswith("TN_"):
                            meta["doc_number"] = "TR-" + dn[3:]
                    definition_meta = meta
                    if meta:
                        group_metadata[group_name] = meta
                except ET.ParseError:
                    pass

        for test_elem in group_elem.findall("test"):
            name = test_elem.get("name")
            script = test_elem.get("script")
            desc_elem = test_elem.find("description")
            description = desc_elem.text.strip() if desc_elem is not None and desc_elem.text else ""

            spec = TestSpec(name, script, description)

            # A test definition, named by the group or found in the script
            # directory, ranks between the group and the suite.
            directory_meta = _parse_test_definition(
                autotest_dir.parent, _test_group(spec)) or {}
            defined = (definition_meta.get("classification")
                       or directory_meta.get("classification"))
            if defined and not group_elem.get("classification"):
                spec.classification = defined
            else:
                spec.classification = resolve_classification(
                    group_elem, root, DEFAULT_CLASSIFICATION)

            ds_elem = test_elem.find("data-source")
            if ds_elem is not None:
                spec.data_source_level = ds_elem.get("level", "")

            for of_elem in test_elem.findall("output-file"):
                output_name = of_elem.get("name")
                recording_name = of_elem.get("baseline")
                of_spec = OutputFileSpec(output_name, recording_name)
                of_spec.global_tolerances = global_tols

                # Merge per-test tolerance overrides from tolerances.xml
                if name in per_test_overrides:
                    override = per_test_overrides[name].get(recording_name)
                    if override:
                        of_spec.properties = override.properties.copy()
                        if override.default_tol_abs is not None:
                            of_spec.default_tol_abs = override.default_tol_abs
                        if override.default_tol_rel is not None:
                            of_spec.default_tol_rel = override.default_tol_rel

                spec.output_files.append(of_spec)

            tests.append(spec)

    return paths, tests, group_metadata, suite_metadata


# Path conventions for a script run, expressed as JSBSim command-line options.
# These were previously baked into TestPlane's test / test-fg / bridge-test
# modes; they live here now so the runner drives stock JSBSim.exe directly.
_PATH_CONVENTIONS = {
    "dcs": ["--root=.", "--aircraft-path=EFM", "--engine-path=EFM/Engines",
            "--systems-path=EFM/Systems", "--init-path=autotest/init"],
    "fg": ["--root=.", "--aircraft-path=.", "--engine-path=Engines",
           "--systems-path=Systems", "--init-path=autotest/init"],
    "bridge": ["--root=.", "--aircraft-path=EFM", "--engine-path=EFM/Engines",
               "--systems-path=EFM/Systems", "--init-path=autotest/init",
               "--property=simulation/models/propagate/enabled=0",
               "--property=simulation/models/groundreactions/enabled=0"],
}


def resolve_jsbsim_exe(args):
    """Locate the standalone JSBSim.exe script runner.

    Resolution order, first existing wins: --jsbsim, JSBSIM_EXE, alongside
    --testplane, the local CMake build tree, then PATH. Exits with guidance
    if none is found.
    """
    candidates = []
    # An executable named explicitly is used or refused, never replaced by
    # another one further down the list.
    for source, named in (("--jsbsim", args.jsbsim),
                          ("JSBSIM_EXE", os.environ.get("JSBSIM_EXE"))):
        if named and not Path(named).is_file():
            print(f"ERROR: {source} names {named}, which is not a file.")
            sys.exit(2)
    if args.jsbsim:
        candidates.append(Path(args.jsbsim))
    if os.environ.get("JSBSIM_EXE"):
        candidates.append(Path(os.environ["JSBSIM_EXE"]))
    if args.testplane:
        candidates.append(Path(args.testplane).resolve().parent / "JSBSim.exe")
    repo_root = Path(__file__).resolve().parent.parent
    for cfg in ("Release", "Debug"):
        candidates.append(repo_root / "build" / "JSBSim" / "src" / cfg / "JSBSim.exe")

    for c in candidates:
        if c and c.is_file():
            return c.resolve()

    found = shutil.which("JSBSim") or shutil.which("JSBSim-bin")
    if found:
        return Path(found).resolve()

    tried = "\n  ".join(str(c) for c in candidates) or "(none)"
    print("ERROR: JSBSim.exe not found. Tried:\n  " + tried +
          "\nSpecify with --jsbsim or set JSBSIM_EXE.")
    sys.exit(2)


# JSBSim ends a run that threw an exception with this message on stderr.
_FATAL_RE = re.compile(
    r"FATAL ERROR: JSBSim terminated with an exception\.\s*The message was:\s*(.+)")


def describe_jsbsim_failure(returncode, stderr):
    """Return why a JSBSim run did not complete, or None when it ran to the end.

    JSBSim returns 1 both for a failed check and for an exception that ended
    the run, so the exit code alone cannot tell them apart. The exception is
    recognised from its message on stderr. Any other non-zero code is a load or
    usage error, and the last lines of stderr say which. On Windows a negative
    exit code arrives as an unsigned 32 bit value.
    """
    match = _FATAL_RE.search(stderr)
    if match:
        return f"{match.group(1).strip()} (JSBSim ended the run with an exception)"
    if returncode in (0, 1):
        return None
    code = returncode - (1 << 32) if returncode > 0x7FFFFFFF else returncode
    lines = [line.strip() for line in stderr.splitlines() if line.strip()]
    tail = " ".join(lines[-2:])
    return f"exit code {code}" + (f": {tail}" if tail else "")


def plot_file(aircraft_dir, of_spec):
    """Return the path of the comparison plot of one output file."""
    return (Path(aircraft_dir) / "autotest" / "output"
            / f"{Path(of_spec.recording_name).stem}_comparison.png")


def delete_previous_outputs(aircraft_dir, test_spec):
    """Delete the output files and plots of test_spec, where they exist.

    A file found after the run was then written by that run: one that writes
    nothing leaves nothing to compare, promote or show.
    """
    for of_spec in test_spec.output_files:
        (Path(aircraft_dir) / of_spec.output_name).unlink(missing_ok=True)
        plot_file(aircraft_dir, of_spec).unlink(missing_ok=True)


def run_test(jsbsim_exe, aircraft_dir, script_path, mode="dcs", verbose=0):
    """Run a script test via JSBSim.exe and return (returncode, stdout, stderr).

    mode selects the path convention and model set:
        dcs    — DCS mod layout (EFM/, EFM/Engines, EFM/Systems)
        fg     — FlightGear layout (., Engines, Systems)
        bridge — DCS layout with Propagate and GroundReactions disabled,
                 reproducing the model set the EFM bridge runs.

    verbose >= 1 prints the JSBSim command line; verbose >= 2 also prints
    the working directory.

    Check failures are reported by JSBSim on stdout and detected by the
    caller's parse; they do not necessarily set a non-zero return code.
    """
    conv = _PATH_CONVENTIONS.get(mode)
    if conv is None:
        return -1, "", f"unknown mode '{mode}'"
    cmd = [str(jsbsim_exe), f"--script={script_path}"] + conv
    if verbose >= 1:
        print("    cmd: " + subprocess.list2cmdline(cmd))
        if verbose >= 2:
            print(f"    cwd: {aircraft_dir}")
    env = dict(os.environ)
    env.setdefault("JSBSIM_DEBUG", "0")
    try:
        result = subprocess.run(
            cmd,
            cwd=str(aircraft_dir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=300,
            env=env,
        )
        return result.returncode, result.stdout, result.stderr
    except subprocess.TimeoutExpired:
        return -1, "", "JSBSim.exe timed out after 300 seconds"
    except FileNotFoundError:
        return -1, "", f"JSBSim.exe not found at {jsbsim_exe}"


def check_property(output_col, recording_col, tol_spec):
    """
    Compare a single property column between output and recording.
    Returns a PropertyResult.

    Pass condition: max_delta <= tol_abs OR max_delta/|recording| <= tol_rel
    (satisfying either is sufficient).
    """
    delta = np.abs(output_col - recording_col)
    max_delta = delta.max()
    idx_max = delta.idxmax()
    recording_at_max = recording_col.loc[idx_max]

    passed = False
    tol_abs = tol_spec.tol_abs if tol_spec else None
    tol_rel = tol_spec.tol_rel if tol_spec else None

    if tol_abs is not None and max_delta <= tol_abs:
        passed = True

    if not passed and tol_rel is not None:
        # Use near-zero floor to avoid division issues
        ref_magnitude = max(abs(recording_col).max(), 1e-12)
        if max_delta / ref_magnitude <= tol_rel:
            passed = True

    # If no tolerance was specified at all, we can't validate - mark as fail
    if tol_abs is None and tol_rel is None:
        passed = False

    return PropertyResult(
        name=tol_spec.name if tol_spec else output_col.name,
        max_delta=max_delta,
        tol_abs=tol_abs,
        tol_rel=tol_rel,
        recording_at_max=recording_at_max,
        passed=passed,
    )


def compare_csv(output_path, recording_path, of_spec):
    """
    Compare an output CSV against its recording using tolerances from of_spec.
    Returns list of PropertyResult.

    Adapted from JSBSim's isDataMatching() and FindDifferences().
    """
    results = []

    try:
        output_df = pd.read_csv(output_path)
        recording_df = pd.read_csv(recording_path)
    except Exception as e:
        # Return a single failing result for file-level errors
        pr = PropertyResult(
            name="<file-read>",
            max_delta=float("inf"),
            tol_abs=0,
            tol_rel=0,
            recording_at_max=0,
            passed=False,
        )
        results.append(pr)
        return results

    # Structure check: same columns
    out_cols = set(output_df.columns)
    base_cols = set(recording_df.columns)

    if out_cols != base_cols:
        missing = base_cols - out_cols
        extra = out_cols - base_cols
        msg_parts = []
        if missing:
            msg_parts.append(f"missing: {missing}")
        if extra:
            msg_parts.append(f"extra: {extra}")
        pr = PropertyResult(
            name=f"<column-mismatch: {'; '.join(msg_parts)}>",
            max_delta=float("inf"),
            tol_abs=0,
            tol_rel=0,
            recording_at_max=0,
            passed=False,
        )
        results.append(pr)
        return results

    # Structure check: row count
    if len(output_df) != len(recording_df):
        pr = PropertyResult(
            name=f"<row-count: output={len(output_df)} recording={len(recording_df)}>",
            max_delta=float("inf"),
            tol_abs=0,
            tol_rel=0,
            recording_at_max=0,
            passed=False,
        )
        results.append(pr)
        return results

    # Check for NaN indicating data misalignment
    delta = np.abs(output_df - recording_df)
    if delta.isnull().any().any():
        pr = PropertyResult(
            name="<NaN-in-delta: data misalignment>",
            max_delta=float("inf"),
            tol_abs=0,
            tol_rel=0,
            recording_at_max=0,
            passed=False,
        )
        results.append(pr)
        return results

    # Per-property comparison (skip the time column)
    for col in output_df.columns:
        # Skip time column (typically first column, named "Time" or similar)
        col_lower = col.strip().lower()
        if col_lower in ("time", "t", "time (s)", "time(s)"):
            continue

        prop_name = col.strip()
        # A column without any tolerance gets a spec of None values (fails)
        tol_spec = ToleranceSpec(prop_name, *get_tolerance(prop_name, of_spec))

        pr = check_property(output_df[col], recording_df[col], tol_spec)
        pr.name = prop_name  # Use the CSV column name for reporting
        results.append(pr)

    return results


def evidence_label(evidence):
    """Return the words a report shows for the evidence of a reference row."""
    return "held out" if evidence == "held-out" else evidence


def format_report(test_results, aircraft_name, reference_rows=None):
    """Format a human-readable validation report.

    reference_rows is {id: Row}. The report states how many figures of the rows
    of its tests are held out, and lists each marked check with its evidence.
    """
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    lines = []
    lines.append("=" * 66)
    lines.append(f"aceFM Validation Report  --  {aircraft_name}  --  {timestamp}")
    stamp = combined_classification([tr.test_spec for tr in test_results])
    lines.append(f"Classification: {stamp}")
    rows = rows_of_tests(reference_rows, [tr.test_spec for tr in test_results])
    if rows:
        lines.append(f"Reference data: {held_out_statement(rows, test_results)}")
    lines.append("=" * 66)
    lines.append("")

    for tr in test_results:
        if tr.run_error:
            lines.append(f"[ERROR] {tr.test_spec.name}  ({tr.run_error})")
        elif tr.passed:
            parts = []
            if tr.num_total:
                parts.append(f"{tr.num_passed}/{tr.num_total} properties")
            if tr.check_results:
                n_chk_pass = sum(1 for cr in tr.check_results if cr.passed)
                parts.append(f"{n_chk_pass}/{len(tr.check_results)} checks")
            if tr.check_event_results:
                parts.append(f"{tr.num_check_events_fired}/{len(tr.check_event_results)} check events fired")
            if parts:
                lines.append(f"[PASS] {tr.test_spec.name}  ({', '.join(parts)} within tolerance)")
            else:
                lines.append(f"[PASS] {tr.test_spec.name}  (no recordings and no checks: nothing was verified)")
        else:
            parts = []
            if tr.num_failed:
                parts.append(f"{tr.num_failed}/{tr.num_total} properties FAILED")
            chk_fails = [cr for cr in tr.check_results if not cr.passed]
            if chk_fails:
                parts.append(f"{len(chk_fails)}/{len(tr.check_results)} checks FAILED")
            if tr.unfired_check_events:
                parts.append(f"{len(tr.unfired_check_events)}/{len(tr.check_event_results)} check events NOT RUN")
            elif tr.check_event_results:
                parts.append(f"{tr.num_check_events_fired}/{len(tr.check_event_results)} check events fired")
            lines.append(
                f"[FAIL] {tr.test_spec.name} "
                f"({'; '.join(parts)})"
            )
        for cr in tr.check_results:
            if cr.ref is None:
                continue
            row = (reference_rows or {}).get(cr.ref)
            if not cr.condition_met:
                verdict = "condition not met"
            elif cr.passed:
                verdict = "PASS"
            elif within_bound(cr, declared_bound(row)):
                verdict = "FAIL, declared"
            else:
                verdict = "FAIL"
            lines.append(f"       check {cr.ref}: {verdict}, "
                         f"{evidence_label(cr.evidence)}")
        for ref_id in tr.unevaluated:
            evidence = evidence_label(reference_rows[ref_id]["evidence"])
            lines.append(f"       check {ref_id}: not evaluated, {evidence}")

    # Print failure details
    any_failures = False
    for tr in test_results:
        if tr.failures:
            if not any_failures:
                lines.append("")
            any_failures = True
            lines.append(f"  FAILURES - {tr.test_spec.name}:")
            lines.append(
                f"  {'Property':<40s} {'MaxDelta':>10s} {'TolAbs':>10s} "
                f"{'Recording':>10s} {'%Err':>8s}"
            )
            for f in tr.failures:
                tol_abs_str = f"{f.tol_abs:.4g}" if f.tol_abs is not None else "N/A"
                base_str = f"{f.recording_at_max:.4g}" if f.recording_at_max is not None else "N/A"
                pct_str = f"{f.pct_err:.1f}%" if f.pct_err is not None else "N/A"
                lines.append(
                    f"  {f.name:<40s} {f.max_delta:>10.4g} {tol_abs_str:>10s} "
                    f"{base_str:>10s} {pct_str:>8s}"
                )
            lines.append("")

    # Check events that did not run as the script expects
    any_unfired = False
    for tr in test_results:
        if tr.unfired_check_events:
            if not any_unfired:
                lines.append("")
            any_unfired = True
            lines.append(f"  CHECK EVENTS NOT RUN - {tr.test_spec.name}:")
            for cer in tr.unfired_check_events:
                lines.append(f"  '{cer.name}': {cer.message}")
            lines.append("")

    # Scripts expect check events but none fired anywhere: the binary almost
    # certainly lacks the <check> framework, and every check-based test would
    # otherwise look green.
    expects_events = any(tr.check_event_results for tr in test_results)
    fired_any = any(tr.num_check_events_fired for tr in test_results)
    if expects_events and not fired_any:
        lines.append("")
        lines.append("WARNING: no check event fired in any test. Is JSBSim.exe built with the "
                     "<check> framework (feature/autotest-support)?")
        lines.append("")

    # Summary
    num_passed = sum(1 for tr in test_results if tr.passed)
    num_failed = sum(1 for tr in test_results if not tr.passed)
    num_error = sum(1 for tr in test_results if tr.run_error)
    lines.append(f"Overall: {num_passed} PASSED / {num_failed} FAILED", )
    if num_error:
        lines.append(f"         ({num_error} had runtime errors)")
    lines.append("")

    return "\n".join(lines)


def generate_plots(aircraft_dir, tests, test_results, show=False):
    """Generate comparison plots for each test output file vs its recording.

    Returns a dict mapping test_spec.name -> list of plot file paths.
    """
    # The first import of matplotlib initialises a backend and may rebuild the
    # font cache — this can take many seconds (occasionally much longer) with
    # no other output, so announce it before it happens.
    print("  Loading plotting library (matplotlib)...")
    import matplotlib
    # Use the non-interactive Agg backend unless plots are shown. The default
    # on this machine is an interactive GUI backend (tkagg) whose first import
    # initialises Tk and rebuilds the font cache — a multi-second silent stall
    # — and renders every figure more slowly. Agg avoids both.
    if not show:
        matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    val_pkg_dir = Path(aircraft_dir) / "autotest" / "validation-package"
    # Build a lookup from test name to its TestResult for pass/fail info
    result_map = {tr.test_spec.name: tr for tr in test_results}
    plot_paths = {}  # test_name -> [Path, ...]

    # Count the output files that will actually be plotted so progress can be
    # reported as i/N. A plot that hangs then shows exactly which one.
    n_plots = sum(
        1
        for ts in tests
        for of in ts.output_files
        if not (result_map.get(ts.name) and result_map[ts.name].run_error)
        and (Path(aircraft_dir) / of.output_name).exists()
        and (val_pkg_dir / of.recording_name).exists()
    )
    plot_idx = 0

    for test_spec in tests:
        tr = result_map.get(test_spec.name)
        if tr and tr.run_error:
            continue

        for of_spec in test_spec.output_files:
            output_path = Path(aircraft_dir) / of_spec.output_name
            recording_path = val_pkg_dir / of_spec.recording_name

            if not output_path.exists() or not recording_path.exists():
                continue

            plot_idx += 1
            print(f"  Plotting [{plot_idx}/{n_plots}]: {test_spec.name} "
                  f"({Path(of_spec.recording_name).stem})...")

            try:
                output_df = pd.read_csv(output_path)
                recording_df = pd.read_csv(recording_path)
            except Exception:
                continue

            # Find the time column
            time_col = None
            for col in output_df.columns:
                if col.strip().lower() in ("time", "t", "time (s)", "time(s)"):
                    time_col = col
                    break

            time_out = output_df[time_col] if time_col else output_df.index
            time_base = recording_df[time_col] if time_col else recording_df.index

            # Collect data columns common to both (skip time). Output and
            # recording can diverge when the output directive gains or loses a
            # property after the recording was promoted; plotting a column the
            # recording lacks would raise KeyError and abort the whole run, so
            # restrict to the intersection and note any dropped columns.
            base_cols = set(recording_df.columns)
            data_cols = [c for c in output_df.columns
                         if c != time_col and c in base_cols]
            dropped = [c for c in output_df.columns
                       if c != time_col and c not in base_cols]
            if dropped:
                print(f"  NOTE: {test_spec.name}: {len(dropped)} column(s) "
                      f"not in recording, omitted from plot: "
                      + ", ".join(strip_jsbsim_prefix(c) for c in dropped))
            if not data_cols:
                continue

            # Build per-property pass/fail lookup from results
            prop_passed = {}
            if tr:
                for pr in tr.property_results:
                    prop_passed[pr.name] = pr.passed

            # Build per-property failed-check times for segmented line colouring.
            # Maps property name, without prefix and [0], -> failure sim-times.
            prop_fail_times = {}
            if tr:
                for cr in tr.check_results:
                    if not cr.passed and cr.time is not None:
                        key = drop_zero_index(strip_jsbsim_prefix(cr.property))
                        prop_fail_times.setdefault(key, []).append(cr.time)

            n_props = len(data_cols)
            grid_cols = min(4, n_props)
            grid_rows = (n_props + grid_cols - 1) // grid_cols
            fig, axes = plt.subplots(
                grid_rows, grid_cols,
                figsize=(4 * grid_cols, 3 * grid_rows),
                squeeze=False,
            )
            fig.suptitle(
                f"{test_spec.name}\n{test_spec.description}",
                fontsize=12,
                fontweight="bold",
            )

            for i, col in enumerate(data_cols):
                ax = axes[i // grid_cols, i % grid_cols]
                prop_name = col.strip()

                ax.plot(time_base, recording_df[col], "b-", label="Recording", linewidth=1.2)

                # Check if this property has any failed checks — if so, draw
                # the output line in segments: dark-green before the first
                # failure, red from the failure time onward.
                fail_times = prop_fail_times.get(
                    drop_zero_index(strip_jsbsim_prefix(prop_name)))
                if fail_times:
                    t_fail = min(fail_times)  # earliest failure time
                    t_arr = time_out.values if hasattr(time_out, "values") else np.array(time_out)
                    d_arr = output_df[col].values

                    # Segment before failure (inclusive of the boundary sample)
                    mask_before = t_arr <= t_fail
                    mask_after = t_arr >= t_fail
                    if mask_before.any():
                        ax.plot(t_arr[mask_before], d_arr[mask_before],
                                color="#2ca02c", linestyle="--", linewidth=1.0,
                                label="Output")
                    if mask_after.any():
                        ax.plot(t_arr[mask_after], d_arr[mask_after],
                                color="red", linestyle="--", linewidth=1.4,
                                label="Output (FAIL)")

                    # Draw red marker at the failure time(s) and vertical line
                    for ft in sorted(set(fail_times)):
                        ax.axvline(x=ft, color="red", linewidth=0.8, alpha=0.5,
                                   linestyle=":")
                        # Find nearest sample for the marker dot
                        idx = np.argmin(np.abs(t_arr - ft))
                        ax.plot(t_arr[idx], d_arr[idx], "ro", markersize=5,
                                zorder=5)
                else:
                    ax.plot(time_out, output_df[col], "r--", label="Output",
                            linewidth=1.0)

                # Shade the tolerance band around the recording. As in
                # check_property, tol_rel scales the column's largest
                # magnitude and the wider of the two tolerances governs.
                tol_abs, tol_rel = get_tolerance(col, of_spec)
                if tol_abs is None and tol_rel is None:
                    tol_abs = of_spec.default_tol_abs
                    tol_rel = of_spec.default_tol_rel
                if tol_abs is not None or tol_rel is not None:
                    ref_magnitude = max(abs(recording_df[col]).max(), 1e-12)
                    half_width = max(
                        tol_abs or 0.0, (tol_rel or 0.0) * ref_magnitude)
                    parts = []
                    if tol_abs:
                        parts.append(f"{tol_abs:g}")
                    if tol_rel:
                        parts.append(f"{tol_rel * 100:g}%")
                    ax.fill_between(
                        time_base,
                        recording_df[col] - half_width,
                        recording_df[col] + half_width,
                        alpha=0.15,
                        color="blue",
                        label=f"tolerance={' or '.join(parts) or '0'}",
                    )

                # Colour the property label by combined pass/fail
                # (CSV recording comparison AND event check results).
                csv_passed = prop_passed.get(prop_name, None)
                has_check_fail = bool(fail_times)  # reuse from line-drawing lookup
                if has_check_fail and csv_passed is False:
                    status_str = " [FAIL]"
                    title_color = "red"
                elif has_check_fail:
                    status_str = " [CHECK FAIL]"
                    title_color = "red"
                elif csv_passed is False:
                    status_str = " [FAIL]"
                    title_color = "red"
                elif csv_passed is True:
                    status_str = " [PASS]"
                    title_color = "green"
                else:
                    status_str = ""
                    title_color = "black"

                short_name = strip_jsbsim_prefix(prop_name)
                ax.set_title(f"{short_name}{status_str}", fontsize=9, color=title_color, loc="left")
                # De-duplicate legend entries from segmented lines
                handles, labels = ax.get_legend_handles_labels()
                seen = set()
                unique_h, unique_l = [], []
                for h, l in zip(handles, labels):
                    if l not in seen:
                        seen.add(l)
                        unique_h.append(h)
                        unique_l.append(l)
                ax.legend(unique_h, unique_l, fontsize=7, loc="upper right")
                ax.grid(True, alpha=0.3)
                ax.tick_params(labelsize=7)

            # Label bottom row and hide unused cells
            for c in range(grid_cols):
                axes[-1, c].set_xlabel("Time (s)", fontsize=8)
            for i in range(n_props, grid_rows * grid_cols):
                axes[i // grid_cols, i % grid_cols].set_visible(False)
            fig.tight_layout(rect=[0, 0, 1, 0.96])

            # Save as PNG
            plot_path = plot_file(aircraft_dir, of_spec)
            fig.savefig(plot_path, dpi=150)
            if not show:
                plt.close(fig)
            plot_paths.setdefault(test_spec.name, []).append(plot_path)
            print(f"  Plot saved: {plot_path}")

    if show:
        plt.show()

    return plot_paths


def _test_group(test_spec):
    """Extract the group (directory) from a test's script path.

    e.g. script="apu-intake-shutter/apu-intake-cold-dark.xml"
         -> "apu-intake-shutter"
         script="level_accel.xml"
         -> "level_accel"  (falls back to test name)
    """
    script = test_spec.script
    if "/" in script:
        return script.rsplit("/", 1)[0]
    return test_spec.name


_UNIT_SUFFIXES = [
    ("-kts", "kts"),
    ("-fps", "ft/s"),
    ("-deg", "deg"),
    ("-ft", "ft"),
    ("-lbs", "lbs"),
    ("-norm", "norm"),
    ("-percent", "%"),
    ("-pct", "%"),
    ("-rad_sec", "rad/s"),
    ("-psf", "lbf/ft\u00b2"),
    ("-c", "\u00b0C"),
    ("-R", "\u00b0R"),
    ("slugs_ft3", "slug/ft\u00b3"),
]


def _infer_unit(prop_name):
    """Extract unit from a JSBSim property name suffix."""
    for suffix, unit in _UNIT_SUFFIXES:
        if prop_name.endswith(suffix):
            return unit
    return ""


_EVENT_RE = re.compile(r"^(.+?) \(Event (\d+)\) executed at time:\s+([\d.]+)")
_TIMER_PREFIXES = ("[Begin]", "[JSBSIM setup]", "[Load model]", "[Start]", "[End]")

# Regexes for CHECK/EVENT result lines from JSBSim <check> elements
_CHECK_LINE_RE = re.compile(r"^\s+CHECK (PASS|FAIL|ERROR):")
_CHECK_RE = re.compile(
    r"^\s+CHECK (PASS|FAIL): (.+?) = ([\d.eE+\-]+) expected ([\d.eE+\-]+) tol ([\d.eE+\-]+)"
)
_CHECK_MSG_RE = re.compile(
    r"^\s+CHECK (PASS|FAIL): (.+?) = ([\d.eE+\-]+) expected ([\d.eE+\-]+) tol ([\d.eE+\-]+)\s+: (.+)"
)
_EVENT_RESULT_RE = re.compile(
    r"^\s+EVENT (PASS|FAIL): (.+?) \((\d+) of (\d+) checks (?:passed|failed)\)"
    r"(?: at time:\s*([\d.]+))?"
)

# Regex for State Report data lines, e.g.:
#     Local: 51.457696, -0.300000, 3.000016 (geodetic lat, lon, alt ASL in deg and ft)
_IC_DATA_RE = re.compile(
    r"^\s{4}(\w[\w/]*)\s*:\s*"          # frame name (e.g. "Local", "ECI", "Body")
    r"([\d.eE+\-,\s]+?)"                # comma-separated numeric values
    r"\s*\(([^)]+)\)\s*$"               # parenthesised description
)


def _parse_state_report(block):
    """Parse a State Report text block into a list of row dicts.

    Each row has: section, frame, values (str), description.
    Returns (sim_time_str, rows).
    """
    lines = block.splitlines()
    rows = []
    sim_time = ""
    current_section = ""

    for line in lines:
        # Header: "State Report at sim time: 0.000000 seconds"
        tm = re.search(r"State Report at sim time:\s*([\d.]+)\s*seconds", line)
        if tm:
            sim_time = tm.group(1)
            continue

        # Section header (2-space indent): "  Position", "  Orientation",
        # "  Body Rates (relative to given frame, expressed in body frame)"
        sm = re.match(r"^  (\S.+?)\s*$", line)
        # Only accept as section header if it's NOT a data line (no colon
        # followed by numbers)
        if sm and _IC_DATA_RE.match(line):
            sm = None
        if sm:
            # Strip parenthesised qualifiers, e.g.
            # "Body Rates (relative to given frame, ...)" -> "Body Rates"
            current_section = re.sub(r"\s*\(.*\)\s*$", "", sm.group(1))
            continue

        # Data line (4-space indent): "    Local: 51.45, -0.30, 3.00 (desc)"
        dm = _IC_DATA_RE.match(line)
        if dm:
            frame = dm.group(1)
            if frame == "ECEF":
                continue
            raw_vals = [v.strip() for v in dm.group(2).split(",")]
            formatted = []
            for v in raw_vals:
                try:
                    formatted.append(f"{float(v):.2f}")
                except ValueError:
                    formatted.append(v)
            values = ", ".join(formatted)
            desc = dm.group(3)
            rows.append({
                "section": current_section,
                "frame": frame,
                "values": values,
                "description": desc,
            })

    return sim_time, rows


def parse_testplane_output(stdout):
    """Parse TestPlane.exe stdout into structured sections.

    Returns a dict with:
        initial_conditions: list of row dicts (section, frame, values, description)
        ic_sim_time: str — sim time from the State Report header
        events: list of dicts — each with name, index, time, properties
        checks: list of dicts, one per check line that carries a number
        unread: list of dicts (event, position), one per other check line
        event_results: list of dicts, one per EVENT PASS/FAIL line
    """
    lines = stdout.splitlines()
    ic_rows = []
    ic_sim_time = ""
    events = []

    # --- Extract initial conditions (State Report at sim time: ...) ---
    # The block starts with "State Report at sim time:" and contains
    # indented subsections (Position, Orientation, Velocity, Body Rates).
    # It ends at the first non-blank, non-indented line after content has
    # been seen, or at a known boundary like "---- JSBSim Execution".
    ic_start = None
    ic_end = None
    for i, line in enumerate(lines):
        if "State Report at sim time:" in line:
            ic_start = i
        elif ic_start is not None:
            if line.startswith("---- JSBSim Execution"):
                ic_end = i
                break
            # End when we hit a non-blank line that isn't indented
            # (the State Report body is entirely indented)
            if line.strip() and not line.startswith(" "):
                ic_end = i
                break

    if ic_start is not None:
        end = ic_end if ic_end is not None else len(lines)
        block = "\n".join(lines[ic_start:end]).rstrip()
        ic_sim_time, ic_rows = _parse_state_report(block)

    # --- Extract events and CHECK results (in a single pass) ---
    # The CHECK lines of an event precede its EVENT result line, which carries
    # the time at which the event fired, so they are held until that line
    # arrives. The header line printed by a <notify> opens an event block whose
    # property lines are collected for the report.
    checks = []
    event_results = []
    pending_checks = []
    unread = []
    pending_unread = []
    event = None
    position = 0  # of the next check line within the firing event
    for line in lines:
        m = _EVENT_RE.match(line)
        if m:
            event = {
                "name": m.group(1),
                "index": int(m.group(2)),
                "time": float(m.group(3)),
                "properties": OrderedDict(),
            }
            events.append(event)
            continue
        cm = _CHECK_RE.match(line)
        # Every check of an event prints one line, so counting all of them
        # gives each result the position of its <check> in the script.
        if _CHECK_LINE_RE.match(line):
            position += 1
        if cm:
            mm = _CHECK_MSG_RE.match(line)
            pending_checks.append({
                "passed": cm.group(1) == "PASS",
                "property": cm.group(2),
                "actual": float(cm.group(3)),
                "expected": float(cm.group(4)),
                "tolerance": float(cm.group(5)),
                "message": mm.group(6) if mm else "",
                "time": None,
                "event": None,
                "position": position - 1,
            })
            continue
        if _CHECK_LINE_RE.match(line):
            # CHECK ERROR, or a value that is not a number
            pending_unread.append({"event": None, "position": position - 1})
            continue
        em = _EVENT_RESULT_RE.match(line)
        if em:
            fired_at = float(em.group(5)) if em.group(5) else None
            for check in pending_checks:
                check["time"] = fired_at
                check["event"] = em.group(2)
            for check in pending_unread:
                check["event"] = em.group(2)
            position = 0
            checks.extend(pending_checks)
            pending_checks = []
            unread.extend(pending_unread)
            pending_unread = []
            event_results.append({
                "passed": em.group(1) == "PASS",
                "name": em.group(2),
                "count": int(em.group(3)),
                "total": int(em.group(4)),
                "time": fired_at,
            })
            continue
        # Property lines of the notify (4-space indent with " = ")
        if event is not None and line.startswith("    ") and " = " in line:
            key, _, val = line.strip().partition(" = ")
            event["properties"][key] = val
        else:
            event = None
    checks.extend(pending_checks)
    unread.extend(pending_unread)

    return {
        "initial_conditions": ic_rows,
        "ic_sim_time": ic_sim_time,
        "events": events,
        "checks": checks,
        "unread": unread,
        "event_results": event_results,
    }




_NS = "urn:aviastorm:autotest-results:1.0"


def _xslt_href(xml_path, xslt_name):
    """Ensure the XSLT is in the same directory as the XML and return its name.

    Copies the stylesheet from schema/ into the output directory so browsers
    can resolve it (same-origin policy blocks cross-directory file:// refs).
    Returns the bare filename for use in <?xml-stylesheet?>.
    """
    schema_dir = Path(__file__).resolve().parent / "schema"
    xslt_src = schema_dir / xslt_name
    if not xslt_src.exists():
        return None
    xslt_dest = xml_path.parent / xslt_name
    # Copy if missing or source is newer
    if not xslt_dest.exists() or xslt_src.stat().st_mtime > xslt_dest.stat().st_mtime:
        shutil.copy2(xslt_src, xslt_dest)
    return xslt_name


def _pretty_xml(root_elem, stylesheet=None):
    """Serialize an ElementTree root to pretty-printed XML bytes (UTF-8).

    If stylesheet is provided, inserts an <?xml-stylesheet?> PI after the
    XML declaration so browsers can render via XSLT.
    """
    rough = ET.tostring(root_elem, encoding="unicode")
    parsed = minidom.parseString(rough)
    if stylesheet:
        pi = parsed.createProcessingInstruction(
            "xml-stylesheet", f'type="text/xsl" href="{stylesheet}"')
        parsed.insertBefore(pi, parsed.documentElement)
    return parsed.toprettyxml(indent="  ", encoding="utf-8")


def _se(parent, tag, text=None, **attribs):
    """Create a sub-element with optional text and attributes."""
    elem = ET.SubElement(parent, tag, **attribs)
    if text is not None:
        elem.text = str(text)
    return elem


def generate_xml_report(aircraft_dir, tests, test_results, plot_paths,
                        group_metadata=None, suite_metadata=None,
                        reference_rows=None, suite_tests=None):
    """Generate one XML report per test group in output/.

    A group whose tests carry rows of reference_rows ({id: Row}) lists them in
    <reference-points> and states in the metadata how many figures are held
    out.

    suite_tests is every test of the suite; a report that holds only some of the
    tests of its group states how many it holds.

    Returns a dict mapping group_name -> Path to generated XML file.
    """
    output_dir = Path(aircraft_dir) / "autotest" / "output"
    result_map = {tr.test_spec.name: tr for tr in test_results}

    # Group tests by script directory
    groups = OrderedDict()
    for test_spec in tests:
        group = _test_group(test_spec)
        groups.setdefault(group, []).append(test_spec)
    group_sizes = Counter(_test_group(t) for t in suite_tests or tests)

    # Resolve group metadata
    group_defs = {}
    if group_metadata:
        group_defs = group_metadata
    else:
        for group in groups:
            td = _parse_test_definition(aircraft_dir, group)
            if td:
                group_defs[group] = td

    written = {}
    for group, group_tests in groups.items():
        root = ET.Element("autotest-report", xmlns=_NS)

        # -- metadata --
        meta_elem = _se(root, "metadata")
        td = group_defs.get(group, {})

        doc_number = td.get("doc_number", "")
        if doc_number and not doc_number.endswith("-AT"):
            doc_number += "-AT"
        doc_title = (group.replace("-", " ").replace("_", " ").title()
                     + " - Autotest Results")
        doc_date = datetime.now().strftime("%d %b %Y").upper()

        _se(meta_elem, "document-number", doc_number)
        _se(meta_elem, "title", doc_title)
        _se(meta_elem, "date", doc_date)
        _se(meta_elem, "aircraft", td.get("aircraft", ""))
        _se(meta_elem, "system", td.get("system", ""))
        _se(meta_elem, "ata-chapter", td.get("ata_chapter", ""))
        _se(meta_elem, "reference", td.get("reference", ""))
        _se(meta_elem, "revision", td.get("revision", "A (Initial Release)"))
        _se(meta_elem, "prepared-by", td.get("author", ""))
        _se(meta_elem, "classification",
            combined_classification(group_tests))
        sm = suite_metadata or {}
        if sm.get("company"):
            _se(meta_elem, "company", sm["company"])
        if sm.get("logo"):
            _se(meta_elem, "logo", sm["logo"])
        group_rows = rows_of_tests(reference_rows, group_tests)
        group_results = [result_map[t.name] for t in group_tests
                         if t.name in result_map]
        if group_rows:
            _se(meta_elem, "held-out",
                held_out_statement(group_rows, group_results))

        if len(group_tests) < group_sizes[group]:
            _se(meta_elem, "partial-run",
                f"Partial run: {len(group_tests)} of {group_sizes[group]} "
                "tests of this group")

        # -- group summary --
        n_pass = sum(1 for tr in group_results if tr.passed)
        n_fail = sum(1 for tr in group_results
                     if not tr.passed and not tr.run_error)
        n_error = sum(1 for tr in group_results if tr.run_error)
        n_total = len(group_results)
        _se(root, "summary",
            passed=str(n_pass), failed=str(n_fail),
            errors=str(n_error), total=str(n_total))

        if group_rows:
            add_reference_points(root, group_rows, group_results)

        # -- per-test sections --
        for test_spec in group_tests:
            tr = result_map.get(test_spec.name)
            test_elem = _se(root, "test", name=test_spec.name)
            _se(test_elem, "description", test_spec.description or "")

            if tr is None:
                _se(test_elem, "result", status="not-run")
                continue

            if tr.run_error:
                res = _se(test_elem, "result", status="error")
                _se(res, "message", tr.run_error)
                continue

            status = "pass" if tr.passed else "fail"
            result_attrs = {
                "properties-passed": str(tr.num_passed),
                "properties-total": str(tr.num_total),
            }
            if tr.check_results:
                n_chk_pass = sum(1 for cr in tr.check_results if cr.passed)
                result_attrs["checks-passed"] = str(n_chk_pass)
                result_attrs["checks-total"] = str(len(tr.check_results))
            if tr.check_event_results:
                result_attrs["check-events-fired"] = str(tr.num_check_events_fired)
                result_attrs["check-events-expected"] = str(len(tr.check_event_results))
            _se(test_elem, "result", status=status, **result_attrs)

            # property-results
            if tr.property_results:
                pr_container = _se(test_elem, "property-results")
                for pr in tr.property_results:
                    attrs = {
                        "name": strip_jsbsim_prefix(pr.name),
                        "max-delta": "INF" if math.isinf(pr.max_delta) else f"{pr.max_delta:.6g}",
                        "passed": str(pr.passed).lower(),
                    }
                    if pr.tol_abs is not None:
                        attrs["tol-abs"] = f"{pr.tol_abs:g}"
                    if pr.tol_rel is not None:
                        attrs["tol-rel"] = f"{pr.tol_rel:g}"
                    if pr.recording_at_max is not None:
                        attrs["recording-at-max"] = f"{pr.recording_at_max:.6g}"
                    _se(pr_container, "property", **attrs)

            # check-results
            if tr.check_results:
                cr_container = _se(test_elem, "check-results")
                for cr in tr.check_results:
                    attrs = {
                        "property": strip_jsbsim_prefix(cr.property),
                        "expected": f"{cr.expected:g}",
                        "actual": f"{cr.actual:g}",
                        "tolerance": f"{cr.tolerance:g}",
                        "passed": str(cr.passed).lower(),
                    }
                    if cr.time is not None:
                        attrs["time"] = f"{cr.time:g}"
                    if cr.message:
                        attrs["message"] = cr.message
                    check_elem = _se(cr_container, "check", **attrs)
                    if cr.ref is not None:
                        mark_check(check_elem, cr.ref, cr.ref_source)
                        check_elem.set("evidence", cr.evidence)
                        if not cr.condition_met:
                            check_elem.set("condition", "not met")

            # check-events: did each check-bearing event of the script fire
            if tr.check_event_results:
                ce_container = _se(test_elem, "check-events")
                for cer in tr.check_event_results:
                    attrs = {
                        "name": cer.name,
                        "checks": str(cer.expected_checks),
                        "fired": str(cer.fired),
                        "repeating": str(cer.repeating).lower(),
                        "passed": str(cer.passed).lower(),
                    }
                    if cer.message:
                        attrs["message"] = cer.message
                    _se(ce_container, "check-event", **attrs)

            # initial-conditions and events from parsed stdout
            if tr.stdout:
                parsed = parse_testplane_output(tr.stdout)

                if parsed["initial_conditions"]:
                    ic_container = _se(test_elem, "initial-conditions")
                    for row in parsed["initial_conditions"]:
                        _se(ic_container, "condition",
                            section=row["section"], frame=row["frame"],
                            values=row["values"],
                            description=row["description"])

                if parsed["events"]:
                    ev_container = _se(test_elem, "events")
                    for ev in parsed["events"]:
                        ev_elem = _se(ev_container, "event",
                                      name=ev["name"],
                                      time=f"{ev['time']:.3f}")
                        for k, v in ev["properties"].items():
                            _se(ev_elem, "property", name=k, value=v)

            # plots
            test_plots = plot_paths.get(test_spec.name, [])
            if test_plots:
                plots_container = _se(test_elem, "plots")
                for pp in test_plots:
                    _se(plots_container, "plot", file=pp.name)

        # Write XML (with browser-viewable XSLT reference)
        xml_path = output_dir / f"{group}.xml"
        xslt_href = _xslt_href(xml_path, "autotest-report-html.xslt")
        xml_path.write_bytes(_pretty_xml(root, stylesheet=xslt_href))
        written[group] = xml_path
        print(f"  XML report saved: {xml_path}")

    return written


def generate_xml_summary(aircraft_dir, aircraft_name, tests, test_results,
                         xml_reports, group_metadata=None,
                         suite_metadata=None, reference_rows=None):
    """Generate a summary XML file linking to per-group XML reports."""
    output_dir = Path(aircraft_dir) / "autotest" / "output"
    result_map = {tr.test_spec.name: tr for tr in test_results}

    root = ET.Element("autotest-summary", xmlns=_NS)

    # metadata
    meta_elem = _se(root, "metadata")
    _se(meta_elem, "aircraft", aircraft_name)
    _se(meta_elem, "date", datetime.now().strftime("%d %b %Y").upper())
    _se(meta_elem, "classification", combined_classification(tests))
    sm = suite_metadata or {}
    if sm.get("company"):
        _se(meta_elem, "company", sm["company"])
    if sm.get("logo"):
        _se(meta_elem, "logo", sm["logo"])
    suite_rows = rows_of_tests(reference_rows, tests)
    if suite_rows:
        _se(meta_elem, "held-out",
            held_out_statement(suite_rows, test_results))

    # overall summary
    n_pass = sum(1 for tr in test_results if tr.passed)
    n_fail = sum(1 for tr in test_results
                 if not tr.passed and not tr.run_error)
    n_error = sum(1 for tr in test_results if tr.run_error)
    n_total = len(test_results)
    _se(root, "summary",
        passed=str(n_pass), failed=str(n_fail),
        errors=str(n_error), total=str(n_total))

    # Resolve group metadata
    group_defs = {}
    if group_metadata:
        group_defs = group_metadata
    else:
        groups_set = OrderedDict()
        for t in tests:
            groups_set.setdefault(_test_group(t), [])
        for group in groups_set:
            td = _parse_test_definition(aircraft_dir, group)
            if td:
                group_defs[group] = td

    # groups
    groups = OrderedDict()
    for test_spec in tests:
        group = _test_group(test_spec)
        groups.setdefault(group, []).append(test_spec)

    groups_elem = _se(root, "groups")
    for group, group_tests in groups.items():
        g_results = [result_map[t.name] for t in group_tests
                     if t.name in result_map]
        g_pass = sum(1 for tr in g_results if tr.passed)
        g_fail = sum(1 for tr in g_results
                     if not tr.passed and not tr.run_error)
        g_err = sum(1 for tr in g_results if tr.run_error)

        td = group_defs.get(group, {})
        doc_number = td.get("doc_number", "")
        report_file = f"{group}.xml"

        _se(groups_elem, "group",
            name=group,
            **{"document-number": doc_number},
            report=report_file,
            tests=str(len(g_results)),
            passed=str(g_pass), failed=str(g_fail), errors=str(g_err))

    # all tests
    tests_elem = _se(root, "tests")
    for test_spec in tests:
        tr = result_map.get(test_spec.name)
        group = _test_group(test_spec)
        if tr is None:
            _se(tests_elem, "test", name=test_spec.name, group=group,
                status="not-run", properties="0/0")
        elif tr.run_error:
            _se(tests_elem, "test", name=test_spec.name, group=group,
                status="error", properties="0/0")
        else:
            status = "pass" if tr.passed else "fail"
            _se(tests_elem, "test", name=test_spec.name, group=group,
                status=status,
                properties=f"{tr.num_passed}/{tr.num_total}")

    xml_path = output_dir / "summary.xml"
    xslt_href = _xslt_href(xml_path, "autotest-summary-html.xslt")
    xml_path.write_bytes(_pretty_xml(root, stylesheet=xslt_href))
    print(f"  XML summary saved: {xml_path}")
    return xml_path


_TEST_DEF_FIELDS = ("system", "ata_chapter", "reference", "author", "doc_number",
                     "documentation", "aircraft", "revision", "classification")


def _parse_test_definition(aircraft_dir, group):
    """Parse an optional test-definition.xml from a test group's script directory.

    Returns a dict of metadata fields, or None if the file doesn't exist.
    The doc_number is rewritten to start with TR- (replacing any leading TN-).
    """
    td_path = Path(aircraft_dir) / "autotest" / "scripts" / group / "test-definition.xml"
    if not td_path.exists():
        # Also check one level up in case group is the scripts dir itself
        td_path = Path(aircraft_dir) / "autotest" / group / "test-definition.xml"
    if not td_path.exists():
        return None

    try:
        tree = ET.parse(td_path)
    except ET.ParseError:
        return None

    root = tree.getroot()
    meta = {}
    for field in _TEST_DEF_FIELDS:
        elem = root.find(field)
        if elem is not None and elem.text:
            meta[field] = elem.text.strip()

    # Rewrite doc_number prefix from TN- to TR-
    if "doc_number" in meta:
        dn = meta["doc_number"]
        if dn.startswith("TN-"):
            meta["doc_number"] = "TR-" + dn[3:]
        elif dn.startswith("TN_"):
            meta["doc_number"] = "TR-" + dn[3:]

    return meta if meta else None




def _precision_from_tolerance(tol_spec):
    """Derive a formatting precision from a ToleranceSpec.

    Returns (mode, n) where mode is 'decimals' or 'sigfigs', or None if the
    spec has no usable tolerance. One extra digit of margin is added so
    round-trip noise stays well below the tolerance.
    """
    if tol_spec is None:
        return None
    tol_abs = tol_spec.tol_abs
    tol_rel = tol_spec.tol_rel
    if tol_abs is not None and tol_abs > 0:
        decimals = max(0, int(math.ceil(-math.log10(tol_abs))) + 1)
        return ("decimals", decimals)
    if tol_rel is not None and tol_rel > 0:
        sigfigs = max(1, int(math.ceil(-math.log10(tol_rel))) + 1)
        return ("sigfigs", sigfigs)
    return None


def _format_quantised(value, prec):
    """Format a float to the given precision, trimming trailing zeros."""
    if prec is None or pd.isna(value):
        return value
    mode, n = prec
    if mode == "decimals":
        return np.format_float_positional(
            float(value), precision=n, unique=False, fractional=True, trim="-"
        )
    return np.format_float_positional(
        float(value), precision=n, unique=False, fractional=False, trim="-"
    )


def _quantise_csv_for_recording(output_path, dest_path, of_spec):
    """Write output_path to dest_path, rounding each column to its tolerance.

    Columns with no tolerance (including Time) are written as pandas would
    normally render them.
    """
    df = pd.read_csv(output_path)

    col_prec = {}
    for col in df.columns:
        col_clean = col.strip()
        if col_clean.lower() in ("time", "t", "time (s)", "time(s)"):
            continue
        # Round to the tolerance the comparison applies to this column
        tol = ToleranceSpec(col_clean, *get_tolerance(col_clean, of_spec))
        prec = _precision_from_tolerance(tol)
        if prec is not None:
            col_prec[col] = prec

    if col_prec:
        out_df = df.copy()
        for col, prec in col_prec.items():
            out_df[col] = df[col].map(lambda v, p=prec: _format_quantised(v, p))
    else:
        out_df = df

    out_df.to_csv(dest_path, index=False)


# Data sources whose recordings a whole-suite, group or prefix promote may
# replace. Every other level, and no level at all, is protected.
_UNPROTECTED_SOURCES = ("predicted", "estimated")


def _is_declared(row):
    """Return True when the known_deviation cell of row declares a deviation.

    The cell is a flag or the reason text; empty, false, no and 0 declare none.
    """
    return row["known_deviation"].strip().lower() not in ("", "false", "no", "0")


def declared_bound(row):
    """Return the error a declared deviation of row accepts, or None.

    row is a reference row, or None for a check that has none.
    """
    if row is None or not _is_declared(row):
        return None
    try:
        bound = float(row["deviation_limit"])
    except ValueError:
        return None
    return bound if math.isfinite(bound) else None


def within_bound(check_result, bound):
    """Return True when a failed check is inside a declared deviation bound."""
    return (bound is not None
            and abs(check_result.actual - check_result.expected)
            <= bound + 1e-9)


def judge_reference_point(row, results, unevaluated=False):
    """Return (standing, check result) for one reference row.

    results holds the check results marked with the row's id: none when the
    check did not run, several when its event fired more than once. unevaluated
    is True when a firing printed no readable result for the check. The row
    stands on its worst result. A failure is never reported as agreement,
    whatever the evidence of the row, and no result is agreement when the
    condition of its event did not hold.
    """
    if unevaluated:
        return "not evaluated", None
    if not results:
        return "not run", None
    worst = max(results, key=lambda cr: (not cr.passed,
                                         abs(cr.actual - cr.expected)))
    if not all(cr.condition_met for cr in results):
        return "condition not met", worst
    failed = [cr for cr in results if not cr.passed]
    if failed:
        bound = declared_bound(row)
        if all(within_bound(cr, bound) for cr in failed):
            return "not met, declared", worst
        return "not met", worst
    if row["evidence"] == "fitted":
        return "within limit, fitted", worst
    return "pass", worst


def rows_of_tests(rows, tests):
    """Return the reference rows carried by tests, in the order of the file."""
    names = {t.name for t in tests}
    return [row for row in (rows or {}).values() if row["test"] in names]


def judge_reference_points(rows, test_results):
    """Return [(row, standing, check result)] for rows, from test_results."""
    marked = {}
    unevaluated = set()
    for tr in test_results:
        unevaluated.update(tr.unevaluated)
        for cr in tr.check_results:
            if cr.ref is not None:
                marked.setdefault(cr.ref, []).append(cr)
    return [(row, *judge_reference_point(row, marked.get(row["id"], []),
                                         row["id"] in unevaluated))
            for row in rows]


def figure_of(row):
    """Return the figure a row belongs to; a row naming none is its own."""
    return row["figure"] or row["id"]


def _counted(number, noun):
    return f"{number} {noun}{'' if number == 1 else 's'}"


# Standings that count against a held-out figure.
_NOT_MET = ("not met", "not met, declared", "condition not met",
            "not evaluated")


def held_out_statement(rows, test_results):
    """Return how many figures of rows are held out and how many are not met.

    A figure is not met when any of its held-out rows stands in _NOT_MET.
    Held-out rows whose check did not run are counted as rows.
    """
    figures, not_met, not_run = set(), set(), 0
    for row, standing, _ in judge_reference_points(rows, test_results):
        if row["evidence"] != "held-out":
            continue
        figures.add(figure_of(row))
        if standing in _NOT_MET:
            not_met.add(figure_of(row))
        elif standing == "not run":
            not_run += 1
    statement = (f"{_counted(len(figures), 'reference figure')} held out, "
                 f"{len(not_met)} not met")
    if not_run:
        statement += f", {_counted(not_run, 'row')} not run"
    return statement


def format_error(actual, check_value, unit):
    """Return model less check value, signed, in unit and as a percentage.

    A check value of 0 has no percentage.
    """
    delta = actual - check_value
    text = f"{delta:+g} {unit}".strip()
    if check_value != 0:
        text += f" ({delta / abs(check_value) * 100:+.1f}%)"
    return text


def add_reference_points(root, rows, test_results):
    """Add <reference-points>: one <point> per reference row of a report."""
    container = _se(root, "reference-points")
    for row, standing, cr in judge_reference_points(rows, test_results):
        unit = row["check_unit"]
        attrs = {
            "ref": row["id"],
            "test": row["test"],
            "figure": figure_of(row),
            "reference": f"{row['manual_value']} {row['manual_unit']}".strip(),
            "value": f"{row['check_value']} {unit}".strip(),
            "limit": f"+/- {row['limit']} {unit}".strip(),
            "result": standing,
            "evidence": row["evidence"],
        }
        if cr is not None:
            attrs["model"] = f"{cr.actual:g} {unit}".strip()
            attrs["error"] = format_error(
                cr.actual, float(row["check_value"]), unit)
        if row["evidence"] == "held-out" and row["tests"]:
            attrs["tests"] = row["tests"]
        # known_deviation is the reason, or a bare flag that gives none.
        reason = row["known_deviation"].strip()
        if (standing == "not met, declared"
                and reason.lower() not in ("true", "yes", "1")):
            attrs["reason"] = reason
        _se(container, "point", **attrs)


def promote_decision(test, result, rows, output_path, named=False):
    """Decide whether to promote one output of a test.

    test is the TestSpec, result its TestResult, rows the reference rows as
    {id: Row}, output_path the output file, and named True when the command
    line names the test exactly.

    Returns (should_promote, reason).
    """
    if not Path(output_path).exists():
        reason = "old output not present after delete"
        if result.run_error:
            reason += f"; {result.run_error}"
        return False, reason
    if result.run_error:
        return False, f"test failed: {result.run_error}"
    if result.unfired_check_events:
        cer = result.unfired_check_events[0]
        return False, f"test failed: check event '{cer.name}' {cer.message}"

    # A check that JSBSim reports as an error, or with a value that is not a
    # number, has no entry in check_results.
    evaluated = sum(cer.expected_checks * cer.fired
                    for cer in result.check_event_results)
    if len(result.check_results) < evaluated:
        unread = evaluated - len(result.check_results)
        return False, f"test failed: {unread} check result(s) could not be read"

    failed = [cr for cr in result.check_results if not cr.passed]
    if result.run_return_code != 0 and not failed:
        return False, f"test failed: JSBSim returned {result.run_return_code}"

    declared, beyond = [], []
    for cr in failed:
        bound = declared_bound(rows.get(cr.ref))
        if bound is None:
            return False, (f"test failed: {cr.property} = {cr.actual:g}, "
                           f"expected {cr.expected:g}")
        error = abs(cr.actual - cr.expected)
        if within_bound(cr, bound):
            declared.append(cr.ref)
        else:
            beyond.append(f"{cr.ref} error {error:g}, bound {bound:g}")
    if beyond:
        return False, "beyond deviation bound: " + "; ".join(beyond)

    if not named:
        protection = None
        if test.data_source_level not in _UNPROTECTED_SOURCES:
            level = test.data_source_level or "missing"
            protection = f"protected data source '{level}'"
        elif any(cr.ref is not None for cr in result.check_results):
            protection = "protected data source: reference figures"
        if protection:
            return False, f"{protection}; name the test exactly to promote it"

    if declared:
        return True, "declared deviation: " + ", ".join(declared)
    return True, "passed"


def promote_recordings(aircraft_dir, test_results, rows, named_test=None):
    """
    Copy output CSVs to validation-package as new recordings, for the outputs
    that promote_decision accepts, and print the decision for each.

    Values are quantised to the precision implied by each property's
    tolerance so that insignificant floating-point noise between runs does
    not show up as a git diff on promoted recordings.

    named_test is the test name given on the command line, if any.
    """
    val_pkg_dir = Path(aircraft_dir) / "autotest" / "validation-package"
    val_pkg_dir.mkdir(parents=True, exist_ok=True)

    promoted = []
    for result in test_results:
        test = result.test_spec
        for of_spec in test.output_files:
            output_path = Path(aircraft_dir) / of_spec.output_name
            recording_dest = val_pkg_dir / of_spec.recording_name
            accept, reason = promote_decision(
                test, result, rows, output_path, named=test.name == named_test)
            if not accept:
                prefix = "WARNING: " if reason.startswith("protected") else ""
                print(f"  {prefix}Skipped: {test.name}: "
                      f"{of_spec.output_name} ({reason})")
                continue
            try:
                _quantise_csv_for_recording(output_path, recording_dest, of_spec)
            except Exception as e:
                print(f"  WARNING: quantise failed for {of_spec.output_name} ({e}); copying raw")
                shutil.copy2(output_path, recording_dest)
            promoted.append((test.name, of_spec.output_name, of_spec.recording_name))
            print(f"  Promoted: {of_spec.output_name} -> "
                  f"validation-package/{of_spec.recording_name} ({reason})")

    return promoted


def main():
    # Stream progress line-by-line even when stdout is redirected or piped
    # (e.g. run from a .bat with output captured, or from an IDE). Without
    # this, Python block-buffers non-tty stdout and the per-test progress is
    # withheld in ~8KB chunks, so a run that is working looks frozen.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(line_buffering=True)
        except (AttributeError, ValueError):
            pass

    parser = argparse.ArgumentParser(
        description="aceFM QTG-Style Validation Runner",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--jsbsim",
        default=None,
        help="Path to JSBSim.exe (if omitted: JSBSIM_EXE, alongside "
             "--testplane, the local build tree, then PATH)",
    )
    parser.add_argument(
        "--testplane",
        default=None,
        help="Path to TestPlane.exe; used only as a hint for locating "
             "JSBSim.exe in the same directory",
    )
    parser.add_argument(
        "--mode",
        choices=("dcs", "fg", "bridge"),
        default="dcs",
        help="Path convention: dcs (EFM layout), fg (FlightGear layout), or "
             "bridge (dcs with Propagate and GroundReactions disabled)",
    )
    parser.add_argument(
        "--aircraft",
        required=True,
        help="Path to aircraft mod directory",
    )
    parser.add_argument(
        "--promote",
        action="store_true",
        help="Run the tests, then copy the outputs of those that passed over "
             "their recordings; a protected test must be named exactly",
    )
    parser.add_argument(
        "--show",
        action="store_true",
        help="Display plots interactively (requires matplotlib)",
    )
    parser.add_argument(
        "--fg",
        action="store_true",
        help="Use test-fg mode (FlightGear atmosphere) instead of test",
    )
    parser.add_argument(
        "-v", "--verbose",
        action="count",
        default=0,
        help="Increase verbosity (repeatable). -v shows the JSBSim command "
             "line for each test; -vv adds the working directory, return "
             "code, stderr and resolved output/recording paths; -vvv adds "
             "the full JSBSim stdout.",
    )
    parser.add_argument(
        "test_name",
        nargs="?",
        default=None,
        help="Run only this test (by name attribute in tolerances.xml)",
    )

    args = parser.parse_args()

    mode = "fg" if args.fg else args.mode
    aircraft_dir = Path(args.aircraft).resolve()

    if not aircraft_dir.is_dir():
        print(f"ERROR: Aircraft directory not found at {aircraft_dir}")
        sys.exit(2)

    tolerances_path = aircraft_dir / "autotest" / "validation-package" / "tolerances.xml"
    autotest_xml_path = aircraft_dir / "autotest" / "autotest.xml"

    group_metadata = None
    suite_metadata = {}
    if not autotest_xml_path.exists():
        print(f"ERROR: autotest.xml not found at {autotest_xml_path}")
        sys.exit(2)

    jsbsim_exe = resolve_jsbsim_exe(args)
    print(f"Using JSBSim: {jsbsim_exe}  (mode: {mode})")
    if not tolerances_path.exists():
        print(f"ERROR: tolerances.xml not found at {tolerances_path}")
        sys.exit(2)
    print("Parsing test configuration and tolerances...")
    _, tests, group_metadata, suite_metadata = parse_autotest_config(autotest_xml_path, tolerances_path)

    # Over every test, whichever are selected, and before any of them runs.
    try:
        marks = read_reference_marks(autotest_xml_path, tests)
        reference_rows = read_reference_rows(autotest_xml_path)
    except ReferenceDataError as exc:
        print(f"ERROR: reference data: {exc}")
        sys.exit(2)

    if not tests:
        print("No tests defined")
        sys.exit(0)

    suite_tests = tests

    # Filter to matching tests if requested (exact match or prefix match)
    if args.test_name:
        # Exact match first
        exact = [t for t in tests if t.name == args.test_name]
        if exact:
            tests = exact
        else:
            # Prefix match on name or script directory:
            # "apu" matches "apu-intake-cold-dark" by name,
            # or tests whose script is in "apu-intake-shutter/" by directory
            prefix = args.test_name
            tests = [
                t for t in tests
                if t.name.startswith(prefix) or _test_group(t).startswith(prefix)
            ]
        if not tests:
            print(f"ERROR: No test matching '{args.test_name}' found in tolerances.xml")
            sys.exit(2)
        if len(tests) > 1:
            print(f"Matched {len(tests)} tests: {', '.join(t.name for t in tests)}")

    aircraft_name = aircraft_dir.name

    # Ensure output directory exists
    output_dir = aircraft_dir / "autotest" / "output"
    output_dir.mkdir(parents=True, exist_ok=True)

    # Run tests
    print(f"Running {len(tests)} test(s) for {aircraft_name}...")
    print(f"Classification: {combined_classification(tests)}")
    print()

    n_tests = len(tests)
    test_results = []
    for idx, test_spec in enumerate(tests, 1):
        print(f"  [{idx}/{n_tests}] Running: {test_spec.name} "
              f"({test_spec.script}) -- invoking JSBSim (timeout 300s)...")
        script_path = "autotest/" + test_spec.script
        # Ahead of the script parse, so that a test whose script cannot be
        # read is left with no output either.
        delete_previous_outputs(aircraft_dir, test_spec)
        try:
            expected_events = parse_script_check_events(Path(aircraft_dir) / script_path)
        except (ValueError, ET.ParseError) as exc:
            result = TestResult(test_spec)
            result.run_error = f"script error: {exc}"
            test_results.append(result)
            print(f"    ERROR: {result.run_error}")
            continue
        returncode, stdout, stderr = run_test(
            jsbsim_exe, aircraft_dir, script_path, mode=mode,
            verbose=args.verbose,
        )

        result = TestResult(test_spec)
        result.stdout = stdout
        result.run_return_code = returncode

        if args.verbose >= 2:
            print(f"    return code: {returncode}")
            if stderr.strip():
                print("    stderr:")
                for line in stderr.rstrip().splitlines():
                    print(f"      {line}")
        if args.verbose >= 3:
            print("    stdout:")
            for line in stdout.rstrip().splitlines():
                print(f"      {line}")

        failure = describe_jsbsim_failure(returncode, stderr)
        if failure:
            result.run_error = f"JSBSim.exe failed: {failure[:300]}"
            test_results.append(result)
            print(f"    ERROR: {result.run_error}")
            continue

        # Parse CHECK results from stdout
        parsed_output = parse_testplane_output(stdout)
        script_marks = marks.get(test_spec.script, {})
        # A marked check is evidence only if every check without a ref in its
        # event held.
        other_checks = [chk for chk in (parsed_output["checks"]
                                        + parsed_output["unread"])
                        if (chk["event"], chk["position"]) not in script_marks]
        failed_events = {chk["event"] for chk in other_checks
                         if not chk.get("passed")}
        for chk in parsed_output["unread"]:
            ref_id = script_marks.get((chk["event"], chk["position"]))
            if ref_id is not None:
                result.unevaluated.append(ref_id)
        for chk in parsed_output.get("checks", []):
            check_result = CheckResult(
                property=chk["property"],
                actual=chk["actual"],
                expected=chk["expected"],
                tolerance=chk["tolerance"],
                passed=chk["passed"],
                message=chk.get("message", ""),
                time=chk.get("time"),
            )
            ref_id = script_marks.get((chk["event"], chk["position"]))
            if ref_id is not None:
                mark_check(check_result, ref_id,
                           f"{test_spec.script}, event '{chk['event']}', "
                           f"check {chk['position'] + 1}")
                check_result.evidence = reference_rows[ref_id]["evidence"]
                check_result.condition_met = chk["event"] not in failed_events
            result.check_results.append(check_result)

        if returncode == 1:
            # Check failures detected by JSBSim
            n_chk_fail = sum(1 for cr in result.check_results if not cr.passed)
            if n_chk_fail:
                print(f"    CHECK FAILURES: {n_chk_fail} check(s) failed")

        # Every check-bearing event of the script must have fired, or its
        # checks were never evaluated and a clean run proves nothing.
        result.check_event_results = match_check_events(
            expected_events, parsed_output.get("event_results", []))
        for cer in result.unfired_check_events:
            print(f"    CHECK EVENT NOT RUN: '{cer.name}' {cer.message}")

        if args.promote:
            # In promote mode, skip comparison - just copy outputs
            test_results.append(result)
            continue

        # Compare each output file
        val_pkg_dir = aircraft_dir / "autotest" / "validation-package"
        for of_spec in test_spec.output_files:
            output_path = aircraft_dir / of_spec.output_name
            recording_path = val_pkg_dir / of_spec.recording_name

            if args.verbose >= 2:
                print(f"    output:    {output_path}")
                print(f"    recording: {recording_path}")

            if not output_path.exists():
                result.run_error = f"Output file not found: {output_path}"
                print(f"    ERROR: {result.run_error}")
                break

            if not recording_path.exists():
                result.run_error = (
                    f"Recording not found: {recording_path} "
                    f"(use --promote to establish recordings)"
                )
                print(f"    ERROR: {result.run_error}")
                break

            prop_results = compare_csv(output_path, recording_path, of_spec)
            result.property_results.extend(prop_results)

        test_results.append(result)

    # Handle --promote
    if args.promote:
        print()
        print("Promoting outputs to recordings...")
        promoted = promote_recordings(aircraft_dir, test_results,
                                      reference_rows, named_test=args.test_name)
        if promoted:
            print(f"\n{len(promoted)} file(s) promoted to validation-package/")
        else:
            print("\nNo files promoted")
        sys.exit(0)

    # Comparison plots and XML reports. The reports are written whatever the
    # results, so that none from an earlier run stands for this one.
    print()
    print("Generating comparison plots...")
    plot_paths = generate_plots(aircraft_dir, tests, test_results, show=args.show)
    print()
    print("Generating XML reports...")
    xml_reports = generate_xml_report(
        aircraft_dir, tests, test_results, plot_paths, group_metadata,
        suite_metadata, reference_rows=reference_rows,
        suite_tests=suite_tests
    )

    if not args.test_name:
        print()
        print("Generating XML summary...")
        generate_xml_summary(
            aircraft_dir, aircraft_name, tests, test_results,
            xml_reports, group_metadata, suite_metadata,
            reference_rows=reference_rows
        )

    # Generate report
    print()
    print("Generating text report...")
    report = format_report(test_results, aircraft_name,
                           reference_rows=reference_rows)
    print()
    print(report)

    # Write report to file
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    report_path = output_dir / f"validation_report_{timestamp}.txt"
    report_path.write_text(report)
    print(f"Report written to: {report_path}")

    # Exit code
    all_passed = all(tr.passed for tr in test_results)
    any_error = any(tr.run_error for tr in test_results)

    if any_error:
        sys.exit(2)
    elif all_passed:
        sys.exit(0)
    else:
        sys.exit(1)


if __name__ == "__main__":
    main()
