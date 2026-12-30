# TransitSense Hyderabad 1.0.2 · source release notes

This update builds on v1.0.1 (`6ce187c`). The [source inventory](TREE.txt) remains at 289 files. The licence, bundled map assets, dependencies and saved data formats are unchanged. Transit indexes, private settings, credentials and browser captures stay outside the release.

## Journey planning changes

- Choose a place, an exact indexed stop or a map pin. Manual latitude and longitude entry has been removed from Advanced.
- **Find stop near a map point** lists up to ten indexed bus stops with stop times within 1.8 km. Each result shows straight-line distance and opens that stop’s scheduled departures. A missing or disconnected walking graph leaves geographic matches available.
- Automatic checks directed walking paths to boarding stops and from exit stops. An unfiltered search with a pin or place can also compare a direct mapped walk up to 5 km. The planner ranks supported options by estimated arrival, including waits, walking and applicable allowances. It respects the requested arrival deadline.
- Green dashes show mapped walking paths. A blue line follows the matched bus shape when available. The summary shows distances supported by the geometry, estimated leg durations and total time. Unverified gaps between endpoints and mapped paths are left undrawn. Journey timing includes an allowance for them.
- New map picks clear old place-search errors and bring nearby results into view on mobile. A still-current schedule reply can complete while the tab is in the background. When a route cannot be confirmed, the planner explains the limit and offers a recovery action.

## Real-index validation

Desktop and touch-enabled mobile browser checks used existing local bus schedules, route shapes and a walking graph in read-only mode. **Metro was unavailable.** Bus and walking checks ran without it. No live provider, Gemini or location request was made.

The checks covered pin-to-pin trips with walks at both ends of a scheduled bus ride, a pin and an exact stop in either order, exact stop-to-stop trips, direct walking and selecting a nearby stop for departures. A stop remained discoverable by geographic distance even when the pin had no eligible walking node.

These checks were **bounded and schedule-based**. The planner limits candidate stops, path checks, scheduled connections and search time. A partial search may miss a faster option. Results establish neither universal coverage nor actual boarding, street access or arrival times. The mobile checks used emulated viewports.

## Regression and source checks

- **1,139 Windows tests passed** with Python 3.14, up from 1,122 in v1.0.1. New regressions cover pin and stop identity, both walking legs, disconnected paths, missing indexes, schedule timing, nearby results and removal of coordinate entry.
- The synthetic [browser matrix](scripts/verify_101_browser.py) passed all 24 combinations of Chrome and Edge, six viewport widths and two themes. Separate fixture checks covered touch selection, stale results and background replies.
- The 22 synthetic evaluators produced byte-identical paired results over 44 runs, with 311 fixture rows per pass. These counts are separate from the unittest total.
- The strict source audit checked the 289 inventory files, screened 281 text files, compiled 261 Python files and verified eight pinned assets. Static screening cannot rule out every possible secret.

See [verification commands](README.md#verify-a-clean-source-copy) and [routing limits](ARCHITECTURE.md). The following reviews record the behavior and validation of earlier versions.

---

# TransitSense Hyderabad 1.0.1 · local review only

Based on `6ff150f` (v1.0.0). No release, tag change, migration or deployment. The new inventory has **289 files**: the prior 287 plus [the browser matrix and synthetic demos](scripts/verify_101_browser.py) and [routing regressions](tests/test_recommend.py). The MIT licence and eight pinned map/vendor files are unchanged. No private feeds, interchange list, saved journeys or keys are included.

## What changed and why

| Area | v1.0.0 | Local v1.0.1 |
| --- | --- | --- |
| Routing | The temporary bus planner could stop at three eligible endpoints. A bounded miss did not establish absent service. | Automatic preserves the mode and exact selected ID, tests more directional access candidates, compares schedule-supported options by latest arrival from the requested start, and never recommends a missed deadline. |
| Explore | Mode and lookup selectors came before the fields; two pin buttons. | Start with From/To. One picker follows the active endpoint. Advanced holds filters, transfer limits, coordinates and earlier workflows. A collapsible desktop panel (up to 430 px) becomes a bottom sheet on compact screens. |
| Map | New profiles preferred online tiles; the overview used a fixed camera. | A light local snapshot fills the viewport by default. The map marks its limits, fits the route around overlays and provides a non-GPS reset. Online tiles require an explicit preference. |
| Journeys and assistant | Agent occupied the third tab. | Activity shows selected saved-trip information, deliberate history reads, foreground watch status and synthetic replay. The assistant drawer needs an explicit Load or check; opening it calls no API. |
| Privacy and compatibility | Saved profiles and watch history stayed local by default. | Existing storage formats and APIs remain. The new recommendation is read-only and schedule-only. Search drafts remain in session, not a new persistent location history. |

**Reproduction.** In the fourth-stop test, three nearer stops lead elsewhere. The old action reports `partial_no_option` with the access candidate cap; the new action finds the qualifying fourth boarding stop. Tests vary schedule availability, exact identities including co-located platforms, graph access, direction, departure time, deadline, transfer permission, private configuration and work caps separately. This is a synthetic explanation, not a diagnosis of any unnamed real stop pair. See [algorithm and limits](ARCHITECTURE.md) and [both demos](README.md#synthetic-demo-no-transit-downloads).

## Verification on the local branch

- **1,122 unittest cases passed** (178.100 s), including 12 new recommendation regressions. The 22 UI-matched cases also passed after final presentation refinements. Counts overlap.
- **22 evaluators / 44 runs**, 311 rows per pass, byte-identical paired outputs. **35** Node/loopback integration groups across eight fixture scenarios. Nine local fault cases passed; two simulated model scenarios used seven fixture requests and zero real requests.
- **24/24** fresh Chrome and Edge cases: six widths (320, 375, 768, 1024, 1440, 1920) × two themes × two browsers. Both browsers also completed a two-place, three-option walking/mixed comparison. The matrix checks the offline map and credit, 200% root text and visual zoom, keyboard pin/cancel/swap, transport-filter draft preservation, hit targets, overflow, sampled contrast, reduced motion, drawer focus and explicit loading, deadlines and a no-route recovery. No external page requests, geolocation attempts, real provider/model calls or automatic memory files were observed.
- **28 existing rendered checks** (script entry points) passed in installed Chrome after adapting their selectors and fixing enlarged-text/landscape clipping and responsive map projection assumptions. Includes watch expiry, old saved journeys, explicit history, assistant focus, transfer paths, fallback, markers and simulated safe areas.
- Local fixture observations across the 24 cases: map and state ready in **608 ms median** (409–932); submit to displayed estimate **76.5 ms median** (43–130). Six sampled text pairs per layout: minimum **6.33:1** light and **7.23:1** dark. These are observations on this computer, not performance guarantees or full accessibility certification.
- **Source audit:** 289 inventoried files, 281 text files screened, 261 Python files compiled, eight pinned assets verified. Ran against a byte copy of the listed working sources, cross-checked against tracked paths plus the two new files. The live directory is not a clean release tree: it retains a pre-existing untracked file and local review output. The strict directory guard was not relaxed. Static screening cannot establish that every possible secret is absent.

Reproduce the core checks below from a clean source copy. For the new matrix use `python -B scripts/verify_101_browser.py` with Playwright and installed Chrome and Edge; screenshots and aggregate measurements go to `.review/browser-qa/`, outside the source inventory.

**Limits.** No authorized real timetable indexes were present inside this checkout. No restricted dataset, provider, real Gemini response or private interchange was used. Search remains bounded; other options may exist. Metro needs its schedule. Mixed changes also require an independently verified local pairing, directed pedestrian proof and buffers. Platform access, gates, walking conditions and actual arrival times are not verified. Installed browsers ran headless with canvas, simulated viewports, text scaling and pinch zoom. No physical-device, screen-reader, hardware WebGL or live tile claim is made.

---

# Historical v1.0.0 source review

The following inventory, version-specific defaults and results describe the earlier release only.

**v1.0.0 source-only release, 28 December 2026.** TransitSense is a local, single-user prototype. This review covers the source folder only. It establishes neither live arrival accuracy nor readiness for public hosting.

## Source inventory

[TREE.txt](TREE.txt) lists every file relative to the repository root, including itself. The six subdirectories are `scripts/`, `tests/`, `transitsense/`, `transitsense/web/`, `transitsense/web/basemap/` and `transitsense/web/vendor/`. No wrapper folder is required.

The staging copy began with 321 files. The review removed 41 and retained 280 original paths, including revisions. The interchange audit covered 286 files. Adding `LICENSE` brings the final candidate to **287 files** with 14 at the root, including the fictional configuration example. There are 74 scripts and helpers, 138 test files and helpers, 48 application modules, five first-party web assets and eight third-party or provenance files. Added files are `LICENSE`, `.gitattributes`, `TREE.txt`, `RELEASE.md`, `interchanges.example.json`, `scripts/fixture_checks.py` and `tests/link_fixtures.py`.

## Development and licence scope

Vijay Pagolu developed TransitSense with ChatGPT and Codex assistance. The offline review of commit `1076fae` identified no specific incompatible third-party code. The checkout lacks earlier development history, so the review cannot establish authorship or permissions for every contribution.

The earlier inline icons had no documented source. All 16 application SVGs in `transitsense/web/index.html` were redrawn from simple geometric shapes for this candidate. No external icon paths were used for the replacements. MapLibre graphics remain part of the separate vendor distribution.

The [MIT licence](LICENSE) covers only original TransitSense code by Vijay Pagolu. Copyright (c) 2026 Vijay Pagolu. Third-party code, external assets, map databases, transit data and service content retain their separate terms. Preserve the [third-party notices](THIRD_PARTY_NOTICES.md), MapLibre notices and ODbL attribution independently.

## Reproduce the offline review

Use a clean copy, Python 3.11+ with SQLite and Node.js on PATH. Run from the root in Windows Command Prompt. Keep Python assertions enabled. Use fresh test directories and no credentials. These commands do not require data acquisition.

```cmd
python -B -m transitsense --version
python -B -m scripts.audit_release
python -B -m unittest discover -s tests -v
python -B -m scripts.verify_release
python -B -m scripts.verify_agent_model
python -B -m scripts.verify_v460_local_faults
python -B -m scripts.benchmark_public_search_cache
python -B scripts\verify_ui.py
python -B scripts\verify_v230_access_ui.py
python -B scripts\verify_v250_board_ui.py
python -B scripts\verify_v280_stress_ui.py
```

The evaluator runner discovers the expected 22 modules, checks each workload and selected outcomes, blocks non-loopback networking in workers and compares stdout across two independent runs. It fails on missing or unexpected evaluators, invalid counts, nonzero exits or differing bytes. The unit suite runs separately. Review any warnings and skipped cases explicitly. The numbered filenames preserve internal test identifiers. They do not indicate released product versions.

For optional rendered checks use Playwright for Python and an installed Chrome browser. The following example places screenshots and reports in a disposable local folder. Keep them out of the source distribution.

```cmd
python -B scripts\verify_browser.py --channel chrome --canvas-only --local-basemap --output browser-qa\smoke
python -B scripts\verify_v70_point_browser.py --channel chrome --viewport 1440x900 --output browser-qa\point
python -B scripts\verify_v80_agent_browser.py --channel chrome --viewport 1440x900 --output browser-qa\agent
python -B scripts\verify_v160_auto_watch_browser.py --channel chrome --output browser-qa\watch
python -B scripts\verify_v180_keyboard_browser.py --channel chrome --output browser-qa\keyboard
```

## Icon and provenance review

The source-only revision based on `1076fae` passed 54 targeted tests (12 release audit, 3 basemap, 15 UI and 24 web server), with zero failures, errors or skips. The local UI harness passed 17 integration groups. Chrome passed four map layouts, missing-map fallback, three keyboard layouts, point planning, the assistant and three automatic-watch layouts using synthetic transit fixtures. All 16 SVGs retain their original accessibility attributes and control markup. The 287-file inventory is unchanged. Only the basemap README checksum changed among the eight pinned files.

These are targeted reruns. The earlier full-suite results below describe their respective revisions.

## Earlier verification results

**SOURCE-ONLY VERIFICATION PASSED.** The checks ran on Windows with Python 3.14.6, SQLite, Node.js 24.14.1, Playwright 1.63.0 and installed Chrome 159. No actual transit, online tile or model service was queried. No personal memory database, credentials, real transit index or provider recording was used. A bundled OSM derivative provided real geographic context.

| Check | Observed result |
| --- | --- |
| Complete unittest discovery (286-file revision) | 1,110 passed in 112.681 seconds across 137 test modules. Zero failures, errors or skips. |
| Controlled evaluation | 22 evaluators, 44 processes and identical output on both passes. 311 fixture rows per pass include decisions, watch ticks, matching and memory cases. |
| Model adapter | Both fictional scenarios matched deterministic outcomes. Seven simulated requests and zero real model requests. |
| JavaScript and local HTTP | All 35 integration groups across eight scenarios passed. Includes clean and indexed startup, access screening, fresh, stale and malformed boards, and two stress comparisons. |
| Local readiness | With explicit empty paths, START.cmd --check exited 1 and explained the missing bus index. With synthetic bus, metro, shape and walk indexes the wrapper and strict doctor checks exited 0. |
| Fault recovery | All nine checks passed, including port conflict, restart, token-protected catalog and journey requests, SQLite sidecars, missing or corrupt data and recovery. These nine also appear in unittest discovery. |
| Cache benchmark | 3,500 synthetic rows, three repeat batches, stable responses and unchanged source. No production performance inference. |
| Rendered local map | Chrome canvas passed at 1440 by 900, 768 by 1024, 375 by 812 and 320 by 568. The flow checked planning, evidence, controlled live markers, save, simulated replay and theme persistence. Missing-map fallback also passed. |
| Additional browser scenarios | Point and assistant checks passed at 1440 by 900. Foreground automatic watches and keyboard interaction each passed at 320 by 568, 375 by 812 and 1440 by 900. No external page requests or page errors reported. |
| Source and secrets | 287 files accounted for, 279 text files screened and 259 Python files compiled. All eight pinned assets and notices matched. First-party JavaScript and the Node harness passed syntax checks. |

The MIT candidate passed 98 targeted tests in 13.015 seconds with no failures, errors or skips. This rerun covered the source and licence audit, installation, multimodal planning, point and watch behavior, commutes, walking security, basemap provenance and evaluator runner. Two installation tests used simulated link metadata because Windows denied link creation. The full suite count above belongs to the preceding interchange revision.

The interchange revision reran full unittest discovery, the paired evaluators and the source audit. Other checks in the table record the original staging review. These checks overlap. Do not add fixture rows or UI groups to the unittest count. The listed browser checks used isolated contexts, offline street preferences, intercepted requests and synthetic transit services. Edge could not start in this environment. Chrome was used for the rendered checks. Other optional browser scripts, hardware WebGL, real data downloads and paid or live modes were outside the run.

The release runner prints per-evaluator hashes. The SHA-256 of this run's aggregate JSON output, with LF line endings and the final newline, was `89bc3765090a8d29dc37ea33c65dbf3e23f4712ee4528d10a3382ea1945c4929`. The review retained no screenshots or raw run logs.

### Test environment and corrections

- Windows denied link creation. Eight tests reported warnings and used simulated link counts or reparse metadata where permission was denied. Native link creation and rejection still warrant a check on a permissive Windows host. Actual private export, collision refusal and CLI tests passed with synthetic files. Windows uses exclusive same-directory rename and other platforms retain the hard-link path.
- Tests isolated report paths and stopped their own local HTTP server cooperatively. Browser checks now target the coordinate disclosure, visible endpoint markers, selected-marker close control and scrollable evidence on small screens. The assertion against unsupported route lines remains in place.
- Temporary data was confined to the staging workspace. A Python audit hook restricted networking during review, with dedicated network guards for launcher fixtures and evaluator workers. Live diagnostic commands such as `scripts.audit_live_identity` and `scripts.observe_source_health --live` are outside the offline commands above.

### Static review

The source audit checks paths and sizes, UTF-8 text, common key formats, mail addresses, machine paths, likely opaque feed keys, asset hashes and launcher bytes. The working directory audit excludes Git metadata. The distributed source inventory contains no Git metadata or private configuration. It is a local consistency check. It cannot prove authorship, identify every possible embedded record or certify security.

Ruff 0.16.8 found no undefined names or syntax errors. A separate advisory scan (`ruff check --isolated --no-cache --select S --ignore S101 transitsense scripts`) returned 45 findings. The review excluded the assertion-style rule because the test harness uses assertions. These are the reviewed categories.

| Findings | Review |
| --- | --- |
| 26 SQL construction warnings | The formatted parts select fixed columns, table names, operators or placeholder counts. Runtime values use parameters. |
| 11 URL-opening warnings | The call sites use configured transit or map sources and loopback fixtures. Some optional download paths rely on the host's normal HTTPS and redirect behavior. Prefer verified local inputs or the pinned setup. |
| 5 subprocess and executable lookup warnings | Local launch and developer checks use argument lists. Use trusted Python, Node and GDAL installations and a trusted PATH. |
| 2 ignored exception warnings | These concern closing HTTP error objects. The original request still fails. |
| 1 possible password | The literal names the local token header. The server generates the token at runtime. |

No credential or remaining raw archive identifier was identified by the checks. These findings do not constitute a clean security certification.

## Exclusions from this staging copy

The lists below account for all 41 removed files. Script and test names are relative to the indicated directory.

### Root documents (13)

- `ARCHIVED_REPLAY_V30.md`, `EVALUATION.md`, `HOLDOUT_V22.md`, `LOCAL_FAULT_RECOVERY_V46.md`, `PILOT_READINESS.md` and `VALIDATION.md` described prior runs, private evidence or milestone-specific verification.
- `CONTRIBUTING.md`, `DEMO.md`, `INSTALLATION.md`, `LEGACY_CLI.md`, `LOCAL_MEMORY.md`, `PUBLICATION_CHECKLIST.md` and `ROADMAP.md` contained superseded workflows, examples or internal plans. Current instructions are in [setup](SETUP.md), [security](SECURITY.md), the CLI help and this review.

### Removed from scripts (25)

- `benchmark_archive_search_cache.py`, `demo_check.py`, `evaluate_v220_holdout.py`, `evaluate_v300_replay.py`, `measure_auto_latency.py` and `measure_product_performance.py` relied on archived indexes, historical controls, source-derived IDs or evidence manifests.
- `validate_access_workflow.py`, `validate_bus_connections.py`, `validate_landmarks.py`, `validate_real_west.py`, `validate_stop_boards.py` and `validate_v70_holdouts.py` used fixed geographic, schedule or holdout cases. Independent SQL and path checks for fictional fixtures now live in `fixture_checks.py`.
- `verify_real.py`, `verify_real_basemap.py`, `verify_real_multimodal.py`, `verify_v15_real_access_browser.py`, `verify_v16_real_transfer_browser.py`, `verify_v17_real_saved.py`, `verify_v19_launcher.py`, `verify_v22_real_walk_browser.py` and `verify_v70_real_browser.py` expected real local indexes, copied data or specific public stops.
- `measure_live_coverage.py` and `verify_online_browser.py` required external observations or online tiles. `verify_bus_interactions.py` and `verify_product.py` depended on retired checks or historical evidence.

### Removed from tests (3)

- `test_v18_security.py` checked the retired dated identity report format. The source audit now rejects the entire reports directory. Live identity classification and source policy retain dedicated synthetic tests.
- `test_v100_product_gate.py` checked orchestration of the retired product and archive gates. New tests cover evaluator inventory, reproducibility, output validation and the source audit.
- `test_v170_product_performance.py` checked the retired archived timing tool. The synthetic cache benchmark does not establish production latency.

### Removed within retained files

Archive modes in the departure, walk-to-stops, walking-transfer, automatic-transfer and model checks were retired. The old report pins, frozen manifest checks and archive-only worker tests no longer apply. Synthetic holdout and replay tests retain route, geometry, walk and decision checks. Historical counts and archived results do not carry forward.

Removed all six built-in interchange pairs and verified that none of the 12 prior digests remained in distributed files. The optional local file is ignored by Git and excluded by the source audit. The audit checks the example against the fictional fixture. Tests cover removal after a successful lookup, malformed and partially unmatched lists, directed walking requirements, direct journeys and bus-only isolation. See [local setup](SETUP.md#optional-interchanges).

### Never included in the release

The incoming copy already lacked the private repository and original local data. Excluded classes include Git metadata, `evaluation/`, `candidate-evidence/`, screenshots, recordings, provider payloads, raw or extracted transit archives, timetable excerpts, PBF files, generated databases and sidecars, saved preferences, private exports, environment files, credentials, logs, caches, installed packages, virtual environments and binaries. Synthetic fixture definitions generate temporary test rows locally. The browser renderer and geographic database are the documented third-party exceptions.

## Decisions before any publication

1. The staging copy has no prior authorship history. Confirm rights to any contributed or adapted material before public distribution. The MIT notice covers only the original work identified above.
2. Review permissions for any separately supplied interchange data, mixed-origin schedule terms, and any proposed use of operator records, notices and live positions. This source package supplies no transit feed redistribution rights.
3. Preserve [third-party notices](THIRD_PARTY_NOTICES.md), MapLibre licences, visible map credit, the ODbL text and the [OSM provenance](transitsense/web/basemap/SOURCE.json). Recheck current service terms before any external use. The offline review did not fetch these links or obtain new permissions.
4. The browser defaults to online street tiles. Consult [security and privacy](SECURITY.md) before first use. Live providers, actual Gemini responses, real journeys, public hosting and physical-device accessibility remain unverified.
