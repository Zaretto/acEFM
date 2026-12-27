# acEFM autotest

QTG (Qualification Test Guide)-style regression testing framework for JSBSim aircraft models built for acEFM. 

Compares simulation output CSVs against recordings of earlier runs using configurable tolerances, and generates reports in text/XML/PDF formats with comparison plots.

A recording is the model's own output, kept in `validation-package/`. The `baseline` attribute of an `<output-file>` element names it.

## Running Tests

```bash
# Run all tests for an aircraft
python run_validation.py --aircraft path/to/AircraftMod

# Run a single test by name
python run_validation.py --aircraft path/to/AircraftMod test_name

# Promote the output CSVs of a test to become its new recordings
python run_validation.py --aircraft path/to/AircraftMod --promote test_name

# Use the FlightGear path conventions and atmosphere instead of the DCS ones
python run_validation.py --aircraft path/to/AircraftMod --fg-atmosphere

# Point at a specific JSBSim.exe (otherwise: JSBSIM_EXE, next to --testplane,
# the aceFM CMake build tree, then PATH)
python run_validation.py --aircraft path/to/AircraftMod --jsbsim path/to/JSBSim.exe

# Generate PDF reports (requires Apache FOP on PATH)
python generate_pdf_reports.py --aircraft path/to/AircraftMod
python generate_pdf_reports.py --aircraft path/to/AircraftMod --summary
```

Dependencies: `pandas`, `numpy`, `matplotlib`. PDF generation requires Apache FOP.

## Configuration

`autotest/autotest.xml` defines test groups, scripts, and output files.
`validation-package/tolerances.xml` defines tolerances only.
Both files are required.

### Classification

The classification stamp on reports, console headings and PDFs is selected per
test group, first match wins:

1. `classification` attribute of the `<test-group>`
2. `<classification>` element of the group's `test-definition.xml`
3. `classification` attribute of `<autotest-suite>`
4. `UNCLASSIFIED -- For Simulation Use Only`

A report that covers several classifications (the summary, the text report, or
a script directory shared by groups) lists each one, separated by ` / `.

### Reference data

Each group report lists the rows of its tests under "Validation against
reference data", ahead of the per-test pages: held-out rows first, fitted rows
under their own heading. Each row shows the figure, the value checked, what the
model gave, its error and the limit. A fitted row that is inside its limit reads
"within limit, fitted"; a failure inside `deviation_limit` reads "not met,
declared", with the `known_deviation` text. The report, the summary page and the
text report state how many figures are held out and how many of those are not
met; rows with the same `figure` count once, and a row with an empty `figure`
is its own. A marked check shows "held out" or "fitted" beside its result on the
per-test pages and in the text report. The comparison with the recordings and
its plots stand under "Regression against recordings".

A check that asserts a reference figure is marked `ref="<id>"`. The root of
`autotest.xml` names the CSV file, relative to `autotest/`, and a cut-off date:

```xml
<reference-data file="reference/performance.csv" cutoff="2020-01-01"/>
```

The CSV has one row per marked check, with these columns:

`id,test,figure,manual_value,manual_unit,check_property,check_value,check_unit,derivation,limit,limit_basis,data_date,evidence,tests,known_deviation,deviation_limit,note`

`figure`, `manual_unit`, `check_unit`, `tests`, `known_deviation`,
`deviation_limit` and `note` may be empty. `data_date` is `YYYY-MM-DD` or `YYYY-MM`; a month counts as
its last day. `evidence` is `fitted` or `held-out`.

Before any test runs, on every run and over every test, the suite stops with
exit code 2 when:

- a row is dated on or after the cut-off
- a marked check and its row differ: `property` and `check_property`, `value`
  and `check_value`, `tol_abs` and `limit`, or the `unit` attribute (where the
  check has one) and `check_unit`
- a marked check has no `tol_abs`, or has a `tol_rel`
- a row's `evidence` is empty or is neither `fitted` nor `held-out`
- a `ref` has no row, a row has no check, an id is used twice, or a row's
  `test` is not the test that carries the check
- the node before a marked check, white space aside, is not a comment that
  begins with `ref <id>:` for the id of that check

The comment says where the figure comes from:

```xml
<!-- ref demo-speed: how the figure was read -->
<check ref="demo-speed" property="test/speed-kts" value="300" tol_abs="3"/>
```

The runner reads no more of it than its start, and no comment reaches the
results. The id of a marked check appears as `ref` on its result in the XML
report.

A marked check is evidence only if the condition it was measured at held. When a
check without a `ref` in the same event fails or cannot be evaluated, each row
marked in that event reads "condition not met", with the value of the model
still shown, and its check says the same on the per-test page and in the text
report. A marked check that JSBSim reports as an error, or whose value is not a
number, reads "not evaluated". Neither is a pass or agreement, and a held-out
figure with either counts as not met. A marked check inside a declared deviation
shows as "FAIL, declared" in the text report.

### Promote

`--promote` runs the selected tests and copies the outputs of those that passed
over their recordings, printing each one promoted or skipped with the reason. A
test passes for promote when it ran to the end, every check event fired and no
check failed, other than a declared deviation: a marked check whose row has
`known_deviation` set (the reason, or `true`) and whose error is no larger than
`deviation_limit`, in the unit of `check_value`. The comparison with the
recording plays no part. The error is taken from the value JSBSim prints, so it
is compared with `deviation_limit` at that printed precision.

A test is protected when its `<data-source level="..."/>` is neither
`predicted` nor `estimated` (which includes a missing one), or when it has a
marked check. A protected test is promoted only when the command line gives its
exact name; a whole-suite, group or prefix promote skips it with a warning.

### Tolerance Lookup Order (lowest → highest priority)

1. Global `<default>` tolerance
2. Per-test `<default>` tolerance
3. Global pattern-matched tolerance (fnmatch glob, e.g. `*velocities*`; first
   match wins)
4. Per-test property tolerance

A property entry or pattern written with the `fdm/jsbsim/` prefix applies as one
written without it does.

A property **passes** if `max_delta <= tol_abs` **OR** `max_delta / recording_magnitude <= tol_rel` (either condition sufficient).

## Architecture

### run_validation.py (~1,750 lines)

Core data flow: **parse config → run JSBSim.exe → parse stdout → compare CSVs → generate reports**

Key classes:
- `ToleranceSpec` — single property's abs/rel tolerance
- `GlobalTolerances` — pattern-matched tolerance rules
- `OutputFileSpec` — one output CSV vs its recording
- `TestSpec` — full test definition (script, output files, tolerances)
- `ScriptCheckEvent` — an event in a runscript that carries `<check>` elements
- `PropertyResult` / `CheckResult` / `CheckEventResult` / `TestResult` — comparison results

Key functions:
- `parse_autotest_config()` / `parse_tolerances()` — config parsing
- `resolve_jsbsim_exe()` — finds the JSBSim.exe script runner: `--jsbsim`, `JSBSIM_EXE`, next to `--testplane`, then `aceFM/build/JSBSim/src/{Release,Debug}/JSBSim.exe`, then PATH
- `run_test()` — executes JSBSim.exe via subprocess (300s timeout)
- `parse_script_check_events()` / `match_check_events()` — the executed-checks assertion (see below)
- `parse_testplane_output()` — regex parsing of stdout for initial conditions, events, and JSBSim `<check>` results
- `check_property()` / `compare_csv()` — CSV column comparison against recordings
- `generate_plots()` — matplotlib comparison plots (recording vs output with tolerance bands)
- `generate_xml_report()` / `generate_xml_summary()` — XML reports matching `schema/autotest-results.xsd`
- `format_report()` — human-readable text report
- `promote_decision()` / `promote_recordings()`: decides which outputs are copied to validation-package/, and copies them

### generate_pdf_reports.py

Invokes Apache FOP with XSLT stylesheets from `schema/` to transform XML reports into A4 PDF documents with aviation-style formatting.

### schema/

- `autotest-results.xsd` — XML schema (namespace `urn:aviastorm:autotest-results:1.0`) for report XML
- `autotest-report-html.xslt` / `autotest-report-fo.xslt` — per-group report transforms (HTML / XSL-FO)
- `autotest-summary-html.xslt` / `autotest-summary-fo.xslt` — suite summary transforms

XML reports include `<?xml-stylesheet?>` processing instructions so they render directly in browsers via the HTML XSLT.

## JSBSim.exe Invocation

Each test is a run of the standalone JSBSim script runner from the aircraft mod directory:

```
JSBSim.exe --script=autotest/<script-path> --root=. --aircraft-path=EFM
           --engine-path=EFM/Engines --systems-path=EFM/Systems --init-path=autotest/init
```

`--fg-atmosphere` swaps the DCS path conventions for the FlightGear ones (aircraft in `.`,
engines and systems in `Engines/` and `Systems/`). The path options and the `<check>` framework
come from the fork's `feature/autotest-support` branch, so a stock JSBSim build does not work yet.

Return codes: 0 = all checks passed, 1 = a check failed or never ran, negative = config/load error.

JSBSim also returns 1 when an exception ends the run, for example a script that sets a property the model does not have. The runner recognises the exception message on stderr and reports the test as an error with that message, not as check events that never fired. An executable named with `--jsbsim` or `JSBSIM_EXE` that does not exist is an error; it is never replaced by another one.

Stdout is parsed with regex for:
- State Report sections (initial conditions)
- Event execution lines
- `CHECK PASS/FAIL` lines from JSBSim `<check>` elements
- `EVENT PASS/FAIL` lines, one per firing of an event that carries checks

## Check Events Must Fire

A `<check>` only runs when its event's `<condition>` becomes true. A run that diverges early never reaches the condition, the checks never execute, and the absence of failures is a false pass. The runner therefore asserts execution, not just results:

- Before each run it parses the script for events that carry `<check>` elements (`ScriptCheckEvent`).
- After the run it matches them by name against the `EVENT PASS/FAIL: <name> (n of m checks ...)` lines JSBSim prints. A one-shot event must fire exactly once; a `persistent` or `continuous` event at least once; every firing must have evaluated the declared number of checks.
- An event that never fired fails the test (`CHECK EVENTS NOT RUN` in the text report, `<check-events>` in the XML, `check-events-fired`/`check-events-expected` on `<result>`).
- Two check events with the same name, or a check event without a name, is a script error (exit code 2) because the EVENT lines could not be told apart.
- If scripts expect check events but none fired in any test, the report prints a WARNING: the JSBSim.exe almost certainly lacks the `<check>` framework. That framework lives on the fork's `feature/autotest-support` branch, not upstream master, so after switching the JSBSim submodule to another branch, rebuild `aceFM/build/JSBSim` before trusting a run.

Unit tests for this live in `test_check_events.py`: `python -m unittest test_check_events`.

## Failed and Partial Runs

The output files and plots of the selected tests are deleted before each runs,
and the XML report of each group is written whatever the results, so a report
never shows an earlier run's result for one of them. A run that selects only
some tests of a group replaces that group's report with those tests alone, and
the report says so ("Partial run: 1 of 15 tests of this group"). A named run
leaves `summary.xml` as it was.

## Exit Codes

- 0 = all tests pass
- 1 = any test failure
- 2 = runtime error

## Aircraft-Side Directory Layout

All test artifacts live under the aircraft mod directory, not this repo:

```
AircraftMod/autotest/
├── autotest.xml                    # Master config (new format)
├── scripts/<group>/<test>.xml      # JSBSim runscripts
├── init/                           # Initial condition files
├── data_output/                    # JSBSim output directives
├── output/                         # Generated: CSVs, plots, reports
└── validation-package/
    ├── tolerances.xml              # Tolerance definitions
    └── *.csv                       # Recordings
```
