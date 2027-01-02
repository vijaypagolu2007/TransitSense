# Hyderabad commuter validation protocol

This procedure compares **scheduled possibilities** on one local snapshot. It answers three different questions.

1. Does the planner return something usable when the timetable and directed graph support a journey?
2. Does each proposed option agree with those sources, including its departure, walking gaps and changes?
3. Did a commuter actually arrive as planned? That requires consent and field observations. The offline tests cannot answer it.

See the [measured results](validation_report.md), [blank observation sheet](commuter_observation_template.md) and [source and permission records](../THIRD_PARTY_NOTICES.md). Keep raw requests, identifiers, routes, trip times, screenshots and any observations private. Never send a journey to a remote service for this procedure.

## Freeze before dispatch

Use a quiescent bus schedule, matching bus shapes, directed pedestrian graph and the shipped place map. The comparison supports the reviewed fixed timetable with no explicit transfer rows. It refuses a different schema of service assumptions, a metro index or private interchange configuration during measurement. Keep other data intact. Select appropriate directories in a fresh process.

[Selection](../scripts/commute_reference.py) uses seed 10401, sorted trip and stop keys, a fixed slot order and the first eligible example for each slot. It uses the [independent reference](../scripts/routing_reference.py) without importing the application. The 20 ordered origin–destination pairs must be distinct. Failure to fill a slot invalidates selection. Do not choose replacements based on planner performance.

| Cases | Intended challenge | Evidence needed before running |
|---|---|---|
| C01, C15 | Short ride | 2–5 stop intervals and at least 450 m endpoint separation |
| C02, C13 | Long ride | 15–80 intervals and at least 7 km separation |
| C03, C17 | Dense boarding area | At least six nearer, directionally eligible stops and a directed walk to the reference departure |
| C04, C07 | Pin to stop and stop to pin | One directed access or egress walk |
| C08, C14 | Pin to pin | Both directed walks and the intervening ride |
| C05, C19 | Walking change | Two different trips, a directed connection and enough time to change |
| C06, C16 | Same-stop change | Same platform, different trips and sufficient time |
| C09 | Find nearby and select | Offset map query, geographic order, selected stop and dated one-hour departure board |
| C10, C20 | Direct walking and place search | A directed path, with a matching bundled point feature on C20 |
| C11 | Missed deadline | A valid later option and a deadline one second after the start |
| C12 | Coverage edge | A scheduled endpoint within 1 km of the geographic clip boundary |
| C18 | Unsupported origin | A real snapped point with no indexed stop within 1.8 km and a destination beyond 5 km |

There are five departures on each of 11, 13, 16 and 17 January 2027 (Monday, Wednesday, Saturday and Sunday). There are five in each half-open IST window of 07:00–10:00, 11:00–14:00, 16:00–19:00 and 19:00–22:00. These are time bands and a density proxy. There are no ridership counts, measured crowding or traffic observations. The timetable uses daily service. The generator typically starts three minutes before the reference boarding after accounting for access. This deliberately favors feasible requests. The comparison cannot estimate citywide coverage or holiday operations.

The private `manifest.json` contains the exact latitude, longitude, selected stop IDs where applicable, local departure, deadline, flags, lookup or nearby request, ordered service occurrences, reference walks and arrival bound. `lock.json` binds the manifest and four method files to the interpreter and SQLite version. All four input hashes are checked before and after measurement. Each block records its application hashes and ordered response checksum. A changed file, mismatched block, edited response or pre-existing output stops the comparison. Keep the original artifacts and begin a new review in a fresh source copy if a run is interrupted.

## Verification criteria

- For every timetable leg check service day, exceptions, route and direction, increasing occurrence numbers, permitted boarding and alighting, chronology and timestamp precision. Times beyond 24:00 belong to the original GTFS service date. The [archive check](../scripts/check_commute_gtfs.py) also streams the original local ZIP, matches its checksum to index provenance, and checks reference and returned bus legs against source CSV rows and platform coordinates. It writes no extracted records. Without the matching archive, explicitly report **index only**.
- For reference walks use independent Dijkstra traversal over positive, distance-consistent directed edges. The planner uses A*. For a returned path propagate possible node IDs edge by edge, including duplicate coordinates. Require the canonical endpoint snaps, correct direction, path length, elapsed time, and endpoint allowances. A pin may be within 60 m of the graph. Each indexed stop must be within 30 m. An exact stop needs no walk. A shared street name or a projected straight line supplies no walking evidence.
- Access and egress each allow 1,800 m, a walking change 600 m, and direct walking 5,000 m, including gaps. The model uses 1.2 m/s and conservatively rounds elapsed seconds. Endpoint offsets count for timing and remain undrawn. Changes require the walk plus a five-minute planning buffer. This buffer is an assumption. Graph edges cannot establish the current condition of a gate, crossing, sidewalk or accessible entrance.
- The [scorer](../scripts/benchmark_routing.py) checks each option, time totals, stop and shape order where drawn, and the decision against the original request. Rank the earliest arrival first. Break ties by fewer changes, then by shorter total walking time including allowances. A reference journey gives an achievable upper bound, never proof of the global optimum. A different valid itinerary can beat it. A late but inspectable option counts as route coverage. Recommending it fails the deadline check.
- Count requests with any option out of 20, verified feasible responses out of 19 and correct geographic refusal out of one. Check every alternative, every transfer and every mapped walk separately. Also report the number of recommended responses and first options meeting the reference bound. An invalid alternative fails the option check even if a separate valid alternative exists. An incorrect lookup, scope, recommendation or order is a separate failure.
- Scope is partial if a top-level or nested search reports a limit. Unknown coverage stays unknown. Complete means no declared truncation within the configured search. This does not imply exhaustive network search. Check that the decision explains partial results, including late and empty ones. Separate explicit time-budget flags from wall time. Startup, scoring, HTTP and painting are excluded. Local dispatch includes applicable place lookup, nearby lookup and board work. Use all 20 timings, median of the middle two and nearest-rank P95 (19th). Do not discard slow or empty replies.
- Require zero unverifiable options, incorrect transfers, inconsistent walks, hidden partial decisions or false deadline recommendations. Investigate any lost supported request or timing regression. Keep failed runs. Restored service on a clean retry is a recovery result only. A repeat on the same requests measures sensitivity to execution order and load. Report it separately from the primary comparison.

## Reproduce in Windows Command Prompt

Start **CMD** at the reviewed source root, with local Git history, Python 3.14, Node.js and the existing QA tools available. Browser gates need the already installed Python Playwright package and desktop Chrome and Edge. None of the following commands installs anything. Run each group in order in the same window. Stop on a nonzero exit or an unexpected base commit. Choose a fresh review directory for each run. Keep assertions enabled.

### Prepare the two source roots

Enter an absolute private folder containing `index`, `shapes` and `walk`, without quotes. In a separate prompt enter the full filename of the matching original GTFS ZIP if available. Set each directory explicitly if stored separately. The settings last only for this CMD window.

```cmd
set "PYTHONDONTWRITEBYTECODE=1"
set "PYTHONHASHSEED=104"
set "PYTHONUTF8=1"
set "PYTHONOPTIMIZE="
set "PYTHONPATH="
set "PYTHONHOME="
set "GEMINI_API_KEY="
set "GEMINI_MODEL="
set "TS_INPUT="
set /p "TS_INPUT=Private index parent folder? "
set "TRANSITSENSE_INDEX_DIR=%TS_INPUT%\index"
set "TRANSITSENSE_SHAPE_DIR=%TS_INPUT%\shapes"
set "TRANSITSENSE_WALK_DIR=%TS_INPUT%\walk"
set "TRANSITSENSE_VALIDATION_GTFS="
set /p "TRANSITSENSE_VALIDATION_GTFS=Original bus GTFS ZIP file, or Enter to skip? "
git status --short --branch
git rev-list -n 1 v1.0.3
py -3.14 -B -c "import sys,sqlite3; print(sys.version,sqlite3.sqlite_version)"
call .\START.cmd --check
py -3.14 -B -m scripts.doctor --require-bus-points --require-shapes
if not exist .review mkdir .review
set "SRC=%CD%"
set "REVIEW=%SRC%\.review\validation-104"
set "BASE=%REVIEW%\base"
set "A=%REVIEW%\a\scripts"
set "B=%REVIEW%\b\scripts"
py -3.14 -B -c "from pathlib import Path as P; from scripts.validate_commutes import METHOD; import os; P(os.environ['REVIEW']).mkdir(); dirs=[P(os.environ[k]) for k in ('A','B')]; [d.mkdir(parents=True) for d in dirs]; [(d/n).write_bytes((P('scripts')/n).read_bytes()) for d in dirs for n in (*METHOD,'check_commute_gtfs.py','check_commute_recovery.py')]"
git archive --format=zip --output="%REVIEW%\base.zip" d011e2dc81a5e22e76047e4ed1174548ad0253c7
py -3.14 -B -m zipfile -e "%REVIEW%\base.zip" "%BASE%"
pushd "%BASE%"
cmd /d /c "set TRANSITSENSE_INDEX_DIR=&set TRANSITSENSE_SHAPE_DIR=&set TRANSITSENSE_WALK_DIR=&set TRANSITSENSE_VALIDATION_GTFS=&py -3.14 -m unittest discover -s tests"
popd
```

The expected tag commit is `d011e2dc81a5e22e76047e4ed1174548ad0253c7`. The setup creates a new private review directory. If it already exists, choose a different unused directory in the `REVIEW` line and repeat setup. Keep all earlier runs. Only six evaluation scripts are copied into each pass. The working directory still selects the actual application. Pass the evaluator by **absolute path** so both versions use the same reference and scorer. Do not switch or clean a dirty checkout.

### Run the locked sample

Run one block at a time without another test suite. Freeze both copies before measuring and stop if either binary comparison differs. In pass A run the baseline first for the first ten requests, then the candidate first for the second ten.

```cmd
py -3.14 -B "%A%\validate_commutes.py" freeze
py -3.14 -B "%B%\validate_commutes.py" freeze
set "OUT_A=%REVIEW%\a\.review\commutes-104"
set "OUT_B=%REVIEW%\b\.review\commutes-104"
fc /b "%OUT_A%\manifest.json" "%OUT_B%\manifest.json"
fc /b "%OUT_A%\lock.json" "%OUT_B%\lock.json"
pushd "%BASE%"
py -3.14 -B "%A%\validate_commutes.py" measure baseline first
popd
py -3.14 -B "%A%\validate_commutes.py" measure candidate first
py -3.14 -B "%A%\validate_commutes.py" measure candidate second
pushd "%BASE%"
py -3.14 -B "%A%\validate_commutes.py" measure baseline second
popd
py -3.14 -B "%A%\validate_commutes.py" compare
if defined TRANSITSENSE_VALIDATION_GTFS py -3.14 -B "%A%\check_commute_gtfs.py"
```

For pass B reverse the order within both halves. Keep the sources and data unchanged.

```cmd
py -3.14 -B "%B%\validate_commutes.py" measure candidate first
pushd "%BASE%"
py -3.14 -B "%B%\validate_commutes.py" measure baseline first
py -3.14 -B "%B%\validate_commutes.py" measure baseline second
popd
py -3.14 -B "%B%\validate_commutes.py" measure candidate second
py -3.14 -B "%B%\validate_commutes.py" compare
if defined TRANSITSENSE_VALIDATION_GTFS py -3.14 -B "%B%\check_commute_gtfs.py"
```

Review `comparison.json` in each private output directory. It records counters and case-level results even when coverage is poor. An exit code of zero means comparison completed. Check against the acceptance criteria above. Keep the manifest, per-block JSONL responses and failure reasons private.

### Check failure handling, browsers and the release boundary

```cmd
pushd "%BASE%"
py -3.14 -B "%SRC%\scripts\check_routing_differential.py"
py -3.14 -B "%A%\check_commute_recovery.py"
popd
py -3.14 -B scripts\check_routing_differential.py
py -3.14 -B "%A%\check_commute_recovery.py"
set "TRANSITSENSE_INDEX_DIR="
set "TRANSITSENSE_SHAPE_DIR="
set "TRANSITSENSE_WALK_DIR="
set "TRANSITSENSE_VALIDATION_GTFS="
py -3.14 -m unittest discover -s tests
py -3.14 -B -m scripts.verify_release
py -3.14 -B -m scripts.verify_agent_model
py -3.14 -B -m scripts.benchmark_public_search_cache --rows 3500 --repeats 3
py -3.14 -B -m scripts.benchmark_public_search_cache --rows 10000 --repeats 3
py -3.14 -B -m scripts.verify_v460_local_faults
py -3.14 -B scripts\verify_ui.py
py -3.14 -B scripts\verify_v230_access_ui.py
py -3.14 -B scripts\verify_v250_board_ui.py
py -3.14 -B scripts\verify_v280_stress_ui.py
py -3.14 -B scripts\verify_101_browser.py
git diff --check
git status --short --untracked-files=all
set "TRANSITSENSE_INDEX_DIR=%TS_INPUT%\index"
set "TRANSITSENSE_SHAPE_DIR=%TS_INPUT%\shapes"
set "TRANSITSENSE_WALK_DIR=%TS_INPUT%\walk"
```

The [differential](../scripts/check_routing_differential.py) builds 384 fictional networks, testing direct and same-stop travel on each. It forces the early scan to be considered on small feeds, compares with a full scan, and checks both against exhaustive tuple enumeration. This exercises later express departures, forbidden transfers, pickup permissions, midnight and cutoff boundaries. The separate [fault controls](../scripts/check_commute_recovery.py) use the real input folders and disposable missing or invalid replacements, including an unavailable metro filter, expired date, changed coordinates and an empty area. Each control is followed by a clean request. No real index is damaged or moved.

The optional historical browser checks use the installed Edge executable. Adjust `EDGE_EXE` if needed. Run these in the same interactive CMD window. The loop stops on the first nonzero exit. The browser tests use local fixtures and write under the private review directory.

```cmd
set "EDGE_EXE=%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"
py -3.14 -B scripts\verify_browser.py --executable "%EDGE_EXE%" --output "%REVIEW%\edge\browser" --local-basemap --canvas-only
set "GATES=marker_tap v10_browser v11_browser v120_discovery_browser v12_browser v13_watch_browser v140_auto_advisor_browser v15_access_browser v160_auto_watch_browser"
set "GATES=%GATES% v16_transfer_browser v17_saved_transfer_browser v180_keyboard_browser v18_live_browser v20_board_browser v21_advisor_browser v22_walk_board_browser v23_walk_transfer_browser v280_stress_browser"
set "GATES=%GATES% v30_auto_browser v40_decision_browser v5_ui_gate v60_diagnostics_browser v70_point_browser v80_agent_browser v90_agent_reachability v90_label_browser v90_layout"
py -3.14 -B -c "import os,subprocess,sys; from pathlib import Path as P; out=P(os.environ['REVIEW'])/'edge'; [subprocess.run([sys.executable,'-B','scripts/verify_'+g+'.py','--executable',os.environ['EDGE_EXE'],'--output',str(out/g)],check=True) for g in os.environ['GATES'].split()]"
```

For a manual browser replay, start `call .\START.cmd` in the configured window. Open the printed loopback address in a fresh private window, leave online tiles and provider features off and use **Automatic**. Try C09 by opening **Bus stop departures → Find stop near a map point**, picking the recorded location and selecting the recorded stop. Compare straight-line and mapped distances, then the board and local time. For C08 or C14 choose both pins and set the departure in IST. Check the walk, boarding, ride, alighting and walk sequence, alternatives and partial notice. For a browser variant of C11, choose the recorded stops, select **Direct only**, leave on 11 January 2027 at 17:13 and set a 17:14 deadline. Check that the late options remain visible with a partial-search explanation and no recommendation. Try C18 with its outside origin. The form accepts minutes and a pointer click is approximate. Use the recorded API request for exact seconds and coordinates. Repeat at desktop and touch widths. Record the actual clicked points privately, keep screenshots under `.review` and stop the server with Ctrl+C. The automated fixture matrix is a separate test.

Review every entry of [TREE.txt](../TREE.txt) against Git status, especially new files. The worktree's linked Git control file is outside the release. Export the reviewed files only, screen the bytes before writing and check the ZIP independently. The following command refuses an existing archive. Run without Python optimization.

```cmd
py -3.14 -B -c "import os; from pathlib import Path as P; from zipfile import ZipFile,ZIP_DEFLATED; from scripts import audit_release as a; names=P('TREE.txt').read_text(encoding='utf8').splitlines(); assert all(a.allowed_name(a.safe_name(n)) and P(n).resolve().is_relative_to(P.cwd()) and P(n).stat().st_nlink==1 and not P(n).is_symlink() and not P(n).is_junction() for n in names); data={n:P(n).read_bytes() for n in names}; a.audit(data); z=ZipFile(P(os.environ['REVIEW'])/'source-104.zip','x',ZIP_DEFLATED); [z.writestr(n,b) for n,b in data.items()]; z.close()"
py -3.14 -B -m scripts.audit_release --zip "%REVIEW%\source-104.zip"
py -3.14 -B -c "import os,hashlib; from pathlib import Path as P; z=P(os.environ['REVIEW'])/'source-104.zip'; (z.parent/'zip-digest.txt').open('x').write(hashlib.sha256(z.read_bytes()).hexdigest()+'\n')"
set /p "ZIP_DIGEST="<"%REVIEW%\zip-digest.txt"
py -3.14 -B -m zipfile -e "%REVIEW%\source-104.zip" "%REVIEW%\extracted"
py -3.14 -B -m scripts.verify_installation --zip "%REVIEW%\source-104.zip" --sha256 "%ZIP_DIGEST%" --directory "%REVIEW%\extracted"
```

The installation check compares a fresh extraction with the bytes of the local audited ZIP. This local digest verifies consistency only. It cannot authenticate a publisher. Do not distribute the review folder. The release checker only permits these three validation documents under `docs` and checks the blank form's digest. Static checks cannot establish permission to redistribute a dataset.

## Live bus readiness and approval boundary

This is an offline review of the bundled records dated 25 December 2026 and the existing adapters. No provider page or endpoint was contacted. The provider's current terms, uptime, actual refresh rate, latency and match rates remain unverified.

| Input | What it can establish | Limit |
|---|---|---|
| Local GTFS | Dated scheduled possibilities and timetable precision | Cannot establish that the run operated |
| Status and feed headers | Age, health, static version and consistency | Cannot locate a bus or prove an arrival |
| Vehicle positions | Fresh association with a route where the descriptor qualifies | A position alone cannot identify the rider's run, boarding or ETA |
| Trip updates | Evidence for a specific dated trip when identity and freshness checks agree | A forecast is distinct from a measured event. Do not infer an instance from a headway template |
| Missing, old, contradictory or unbound data | Report unavailable, stale or unknown at the affected level | Never infer cancellation, no service or punctuality from silence. Keep schedule planning available |
| Metro | No local schedule or verified exchange pair for this review | Mirrored advisories do not supply train locations or trip predictions |

[Transport](../transitsense/live.py) allowlists HTTPS endpoints, rejects redirects, limits each response to 30 MiB and uses a 25-second request timeout. [Console](../transitsense/console.py) serializes and caches fetches, including failures, for 30 seconds per URL. [Source diagnostics](../transitsense/source_health.py) check a full dataset, at most 100,000 entities, age up to 90 seconds, future tolerance of 30 seconds, status/header agreement within 30 seconds and expected static versions. [Trip evidence](../transitsense/evidence.py) separately checks the date, descriptors, compatible sources and the 90-second maximum timestamp separation. [Stop-board evidence](../transitsense/stop_board_live.py) limits display to 60 seconds or earlier expiry. Health, route association, trip match and a provider forecast are separate states. These paths do not supply live timing to Automatic.

The [recorded TGSRTC static terms](https://www.tgsrtc.telangana.gov.in/open-data) require credit and accurate representation, with no endorsement implied. **Contains data provided by TGSRTC.** Also credit reclaim.city/India_GTFS, Open Data Telangana, OpenStreetMap contributors and OSRM as applicable. The [catalogue](https://github.com/reclaimchennai/India_GTFS/blob/main/telangana/README.md) and [combined source](https://github.com/reclaimchennai/tgsrtc) have different licence records. The latter declares ODbL. No blanket mixed-feed redistribution right is assumed. The local map retains its ODbL and contributor credits. Preserve the [notices](../THIRD_PARTY_NOTICES.md).

The inherited [live service terms](https://github.com/reclaimchennai/India_GTFS#terms-for-live-data) ask for server caching, 15–30 second polling intervals and the credit **Live bus data: TGSRTC, via [reclaim.city](https://reclaim.city/)**. They do not convey the operator's rights to retain, republish or sell raw positions. Recheck the current operator and intermediary terms before collecting anything.

The existing [source health sampler](../scripts/observe_source_health.py) requires explicit live mode and a matching pinned bus index. It accepts one to three rounds. The [identity audit](../scripts/audit_live_identity.py) runs three rounds when invoked. Both separate rounds by 46 seconds after completion and attempt all three requests before evaluating the status. Running both would also double the proposed traffic budget. Neither script enforces the trial's stop-on-first-failure rule. Before a trial, test that rule with fixtures and use a single process that checks each response before making the next request. Neither collector was run here.

### Proposed bounded trial, awaiting approval

1. Obtain separate permission for a terms review and for a free, read-only trial. Confirm allowed attribution, endpoints, purpose, intervals, deletion and traffic budget. Stop if any permission is unclear, paid access is needed or terms have changed. No login workarounds or scraping.
2. With explicit approval, use at most **three rounds, nine GETs total**. Under the allowlisted TGSRTC base in `live.py`, check `status.json` first. Only after a fresh, successful status fetch `vehicle_positions.json`, check its header, and then fetch `trip_updates.json`. Stop immediately on rejection, unexpected size or format, error, stale status or conflicting versions. Allow at least 46 seconds after a round ends, subject to confirmed terms. No redirects, retries, background watches, location, assistant calls or metro requests.
3. Keep payloads and matching keys only in transient memory. Count requested, successful, fresh, stale, unavailable, conflicting, route-only, uniquely bound and unusable updates separately with denominators. Report latency buckets and version agreement. Suppress small identifying groups. Do not persist raw responses, headers, positions, identifiers, personal endpoints or logs containing them. Close the process to discard the cache.
4. Keep service unverified if checks fail or no match is possible. Review aggregates before considering any broader sampling. A three-round sample cannot establish availability or arrival accuracy.

**Commuter observations require separate consent.** Agree on safe locations, access and deletion first. Copy the [blank template](commuter_observation_template.md) outside the source tree and record attempts prospectively, including misses and diversions. Compare scheduled arrivals with independently observed door openings only for unambiguous dated stop occurrences. Report eligible and excluded counts and mean absolute error in seconds. With no such records, the metric is unavailable.
