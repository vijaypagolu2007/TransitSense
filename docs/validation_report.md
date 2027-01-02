# Hyderabad routing validation · v1.0.4 candidate

**Both versions found a verified option on all 19 deliberately feasible requests in each final pass. All 20 searches per pass were partial.** The earliest supported arrivals were unchanged. The candidate disclosed the partial search in 20/20 decision reasons, up from 19/20. It also retained rides in controlled timeout cases. The evidence cannot establish citywide coverage, a consistent speedup or actual arrival accuracy.

**No passenger journeys were observed. Arrival-time MAE is unavailable.** No live provider, model or location request was needed. Metro was unavailable. Field observations and any live-feed trial need separate approval. See the [protocol and Windows commands](validation_protocol.md) and [blank observation form](commuter_observation_template.md).

## Evidence and comparison

The release comparator is v1.0.3 at `d011e2d`. In the [previous evaluation](../RELEASE.md#local-routing-evaluation), 88 of 96 examples had partial searches. This review selected 20 new ordered endpoint pairs before dispatch. No pair repeated either earlier set. The first and second halves each contain ten fixed cases. In pass A the baseline ran first on the first half, then the candidate ran both halves, then the baseline finished. Pass B reversed the versions. The input files, case manifest, method, interpreter and source versions were checked across both passes.

A separate reader validated the original local GTFS ZIP checksum against the bus index, then streamed its calendar, route, trip, stop and stop-time records. All 21 reference ride occurrences and all 125 returned ride occurrences per version and final pass agreed with source records. Every reference ride and 121/125 returned rides per column had an approximate timepoint at one or both ends. Published times can be estimates even within a valid schedule.

The local bus index was built on 26 December 2026 from feed version `20260901`. It had 3,382 indexed platforms with stop times, 46,834 trips and 1,151,331 stop-time rows. Of these, 1,148,831 had timepoint zero and 507 departures used times at or beyond 24:00. The daily timetable contained no explicit transfer rules or frequency rows. The pedestrian snapshot dated 25 December 2026 had 692,053 snap-eligible nodes and 1,553,514 directed edges. It predates later checks for directional restrictions. Independent forward and reverse shortest-path checks agreed on the 12 reference walks. Edge-by-edge validation covers the stored graph. It cannot verify crossings, entrances, construction, step-free access, walking speed or safety on the ground.

### Final comparison

Each column contains **the same 20 requests** on Windows with Python 3.14.6 and SQLite 3.50.4. Durations are elapsed seconds of local dispatch including any catalog or board lookup. The median and nearest-rank P95 include refusals and time-limited replies. Setup, scoring, HTTP and rendering are excluded.

| Measure | v1.0.3 A | v1.0.4 A | v1.0.3 B | v1.0.4 B |
|---|---:|---:|---:|---:|
| Requests with an option | 19/20 | 19/20 | 19/20 | 19/20 |
| Feasible requests with a verified option | 19/19 | 19/19 | 19/19 | 19/19 |
| First option within the independent time bound | 19/19 | 19/19 | 19/19 | 19/19 |
| Recommended requests | 18/20 | 18/20 | 18/20 | 18/20 |
| Correct missed deadline and geographic refusal | 2/2 | 2/2 | 2/2 | 2/2 |
| Complete / partial / unknown scope | 0 / 20 / 0 | 0 / 20 / 0 | 0 / 20 / 0 | 0 / 20 / 0 |
| Decision reasons disclosing partial scope | 19/20 | 20/20 | 19/20 | 20/20 |
| Valid options | 97/97 | 97/97 | 97/97 | 97/97 |
| Invalid or unverifiable options | 0/97 | 0/97 | 0/97 | 0/97 |
| Verified changes | 31/31 | 31/31 | 31/31 | 31/31 |
| Consistent mapped walks | 87/87 | 87/87 | 87/87 | 87/87 |
| Matched shape / stop-only schematic | 121 / 4 | 121 / 4 | 121 / 4 | 121 / 4 |
| Explicit time-limit flags | 0/20 | 0/20 | 0/20 | 0/20 |
| Dispatch longer than 8 seconds | 0/20 | 0/20 | 0/20 | 0/20 |
| Median seconds | 0.753 | 0.647 | 1.456 | 1.383 |
| P95 seconds | 4.855 | 5.255 | 5.878 | 4.695 |
| Maximum seconds | 5.007 | 7.845 | 6.277 | 6.943 |

In each column the first option used one bus on 14 requests, two buses on three and direct walking on two. Across alternatives there were 18 same-stop waits, 13 walking changes, 37 access walks, 34 egress walks and three direct walks. There were no discrepancies in elapsed walking subtotals, returned ordering, request identity, lookup or deadline decisions. C11 retained late options with no recommendation. C18 correctly explained the lack of a boarding point in range and offered an origin edit. Its destination search still reached a limit.

The best arrival equalled the reference on ten feasible cases and beat it on nine. The reference establishes feasibility only. The ordered trip IDs in every returned option matched across versions within each pass. All four columns contained four stop-only schematics, three in C02 and one in C15. The checker rejects an invented connecting polyline.

The candidate was faster on 13/20 requests in A and 15/20 in B. Median time fell in both passes. P95 rose by 0.399 s in A and fell by 1.184 s in B, calculated before rounding. The worst case was slower on the candidate in both. C09, C14 and C15 took longer on the candidate in both orders. On C14 the candidate attempted 15 versus 12 same-stop searches in A and 12 versus eight in B. On C15 both versions used the same number of checks. C16 took 7.845 s on the candidate in A and 4.695 s in B. Results vary with workload, filesystem caches and execution order. The eight-second soft routing budget cannot guarantee an eight-second response.

The descriptive 95% Wilson interval for 19/19 supported requests is 83.2–100%. For 0/97 invalid options it is 0–3.8%. The sample deliberately contains feasible journeys, alternatives share services, and the repeats reuse all inputs. These intervals illustrate denominator size only. They cannot be applied to commuter demand or to the city.

### Individual requests

All rows were partial. The time columns give elapsed seconds. Candidate option counts were identical in both passes. **List** means the geographic shortlist filled, **stops** the verified-candidate cap, **paths** a walking-attempt limit, **change** a bounded walking-transfer search, **scan** a same-stop transfer limit and **deferred** remaining same-stop pairs. Candidate limits apply to both passes unless marked A or B. These reasons can overlap.

| Case | Test | Options | 1.0.3 A | 1.0.4 A | 1.0.3 B | 1.0.4 B | Candidate limits |
|---|---|---:|---:|---:|---:|---:|---|
| C01 | Short ride | 6 | 5.01 | 1.94 | 4.53 | 3.39 | list, stops, paths, change |
| C02 | Long ride | 3 | 0.68 | 0.73 | 1.45 | 1.35 | list, paths |
| C03 | Dense origin | 3 | 0.25 | 0.23 | 0.68 | 0.46 | list, stops |
| C04 | Pin to stop | 6 | 0.32 | 0.27 | 0.87 | 0.64 | list, stops |
| C05 | Walking change | 6 | 1.80 | 1.60 | 3.53 | 3.76 | list, stops, change |
| C06 | Same-stop change | 6 | 2.01 | 1.87 | 4.31 | 3.79 | list, stops, change |
| C07 | Stop to pin | 5 | 0.48 | 0.29 | 0.64 | 0.62 | list, stops |
| C08 | Two pins | 6 | 1.19 | 1.05 | 2.61 | 2.16 | stops, change |
| C09 | Nearby and board | 6 | 0.47 | 0.56 | 1.15 | 1.42 | list, stops |
| C10 | Direct walk | 6 | 0.35 | 0.30 | 0.74 | 1.74 | stops |
| C11 | Missed deadline | 3 | 0.30 | 0.18 | 0.58 | 0.19 | paths |
| C12 | Clip edge | 6 | 0.50 | 0.30 | 1.18 | 0.57 | stops |
| C13 | Long ride | 3 | 0.12 | 0.05 | 0.27 | 0.14 | list |
| C14 | Two pins | 6 | 4.86 | 5.25 | 5.88 | 6.94 | list, stops, change, scan, deferred |
| C15 | Short ride | 6 | 1.42 | 2.26 | 2.96 | 4.07 | stops, change |
| C16 | Same-stop change | 6 | 3.00 | 7.85 | 6.28 | 4.69 | list, stops, change, scan, deferred A |
| C17 | Dense origin | 6 | 0.83 | 0.55 | 1.46 | 0.48 | list, stops |
| C18 | Outside access | 0 | 0.15 | 0.16 | 0.32 | 0.14 | list, stops |
| C19 | Walking change | 6 | 1.58 | 2.53 | 2.71 | 1.41 | list, change |
| C20 | Place lookup | 2 | 2.08 | 0.95 | 1.74 | 0.98 | list, paths |

Fifteen requests reached a geographic shortlist limit, fifteen a candidate limit, four a path-attempt limit and eight a nested walking-change limit in each final candidate run. A pin or stop can have valid options beyond those ceilings. For a partial answer, check the date, direction, selected stop and departure, and retry with exact platforms where known. Check the actual walk and service before relying on a transfer.

## What failed during development

The first five comparisons used the same 20 requests and intermediate code. They are **excluded from the final comparison** above. Each row gives supported requests out of 19 and elapsed seconds. Both missed requests were visible partial failures. No case was replaced.

| Stage | v1.0.3 supported | Candidate supported | Baseline p50 / p95 | Candidate p50 / p95 | Failure |
|---|---:|---:|---|---|---|
| Initial pass | 19 | 18 | 3.741 / 8.261 | 4.940 / 8.360 | C17 reached the budget during direct schedule work. Baseline C05 also took longer than the feasible reference journey |
| Query change A | 19 | 18 | 3.597 / 8.339 | 5.460 / 8.575 | C02 ran out of time after 22 walk checks and zero direct schedule checks |
| Query change B | 19 | 19 | 2.222 / 7.575 | 2.079 / 6.087 | Both found all feasible requests. The controlled C02 failure still reproduced |
| Selected stops A | 19 | 19 | 2.521 / 7.459 | 1.566 / 8.644 | C19 exhausted the search and shape allowance. Six bus legs used ordered stop schematics. The C20 place query took total dispatch over eight seconds without a routing timeout |
| Selected stops B | 19 | 19 | 2.353 / 7.429 | 1.718 / 7.837 | The six C19 shapes returned. A separate controlled test still lost a pin journey when an optional walk ran long |

All seven comparisons used identical frozen requests. Failures informed engineering decisions. There is **no independent final holdout** here. Run a new preselected set before extending coverage claims.

### How the fixes were checked

| Failure and evidence | Change | Regression evidence |
|---|---|---|
| In a six-stop cluster, an already departed or inactive trip counted as a connection and crowded out the sixth stop. Template times also obscured expired headways. | [Discovery](../transitsense/multimodal.py) preserves the first two positions and prefers plausible active trips in the existing time window. It reuses [boarding rules](../transitsense/routing.py) for exact and estimated headways. A geographic lower bound only affects priority. | `TimedShortlistTests` cover both directions, calendar exceptions, previous service day, missed departures, headways and disconnected walks. These cases use fictional feeds. |
| When the SQL scan overflowed, the selected eligible platform disappeared with the untrusted prefix. | [Shortlisting](../transitsense/point_bus_auto.py) checks the selected key with the same spatial and boarding rules, preserving partial status. A pin never receives a substitute from that prefix. | Forced overflow tests cover selected, forbidden and unselected endpoints. The local snapshot has fewer than 5,000 stops. |
| Busy hubs consumed work reading unrelated trips. The first C17 scan loaded 14,662 departures for only 1,361 eligible occurrences. | [Stop discovery](../transitsense/multimodal.py) joins the anchor and eligible occurrences before loading details. The early [direct scan](../transitsense/routing.py) reads qualifying trip IDs in batches. | Eleven local directional queries returned the same rows with lower SQLite instruction counts. `BusyStopTests` check a second batch, a repeated boarding, a transfer endpoint and an interrupted hint. |
| C02 used the entire budget walking to alternatives. A controlled clock reproduced the loss both with and without a deadline. | Automatic validates both selected platforms, searches their direct ride once, then reuses the shortlists. Later limits retain proven options. | The tests check the number of schedule calls, no new work after cancellation, both endpoint identities, no invented walk and no late recommendation. |
| Once the first mapped stop was reachable, a slow second walk could still prevent any timetable check. This also blocked an exact same-stop change. Six pin and deadline combinations plus one change failed with a controlled clock. | [Automatic](../transitsense/multimodal.py) checks the first verified pair, including access and egress time, then resumes each endpoint with its own remaining allowance. For two selected stops lacking a direct option it can check a permitted same-stop change early. | `EarlyJourneyTests` keep the proven ride under timeout, reject a boarding missed during access, enforce each side’s cap and check cancellation, retry and duplicate scans. Separate four-way pin probes changed from zero schedule calls and zero options to one call and one supported option. |
| A late, partial response omitted the search limit from its reason. | [Recommendation](../transitsense/multimodal.py) explicitly warns that another option could meet the deadline. | C11 in every comparison and a complete late control. |
| Two unmodified Windows suite runs hit one or two HTTP timeouts on the first place query. The two tests passed in isolation and the unchanged full suite also passed. | [Place discovery](../transitsense/places.py) only skips unrelated road and rail geometry when the entire bundled map matches its audited digest. Any other map uses the full decoder. | The two decoders agreed on every eligible feature including polygon anchors. All 4,215 final records and three query outputs matched. Three isolated cold calls had medians of 4.355 s and 0.757 s. Wall time varied with machine load. This small probe cannot prove a universal cause or an HTTP response guarantee. |

The [focused tests](../tests/test_commute_validation.py) also reject edited evidence, wrong calendars, unsupported walks and missing coverage. The changes preserve work limits, the shared eight-second search deadline, cancellation, graph thresholds, service-day interpretation, saved formats and offline defaults.

## Other verification

- Each revision passed the [independent differential](../scripts/check_routing_differential.py) on 768 synthetic requests over 384 networks, of which 625 requests were feasible. The early and full scans each returned 1,599 options with 613 changes. There were zero mismatches and zero truncations. The early path widened 562 times.
- Each version met 14/14 expected responses in [recovery checks](../scripts/check_commute_recovery.py) using the local inputs with disposable missing and malformed controls. Each passed 14/14 clean retries. These controls test failures, not observed service.
- In three additional candidate loopback checks, the client disconnected after SQL work began. The service recorded three cancellations. The next state request completed in 25.9–67.3 ms. A normal retry returned six options with partial coverage. This is a small local check, not a network guarantee.
- Replaying the two earlier 48-case v1.0.3 sets separately from the primary sample exposed timeouts before the first-verified-pair fix (35/48 vs 36/48 on the first set and 46/48 vs 47/48 on the fresh set under load, with zero invalid itineraries). On the final code, both versions supported 48/48 in both sets with zero invalid options, walking discrepancies or missed deadlines; the candidate disclosed partial scope on all 45/45 and 43/43 partial replies while v1.0.3 omitted it on four replies in each set. Best arrivals matched on all 48 replay cases, and on the fresh set the candidate improved one stop-to-pin arrival (1,981 s vs 2,552 s) and matched on 47. Replay median / P95 dispatch was 977.2 ms / 7,929.3 ms on v1.0.3 vs 884.2 ms / 7,978.8 ms on the candidate (three timeouts each). Fresh median / P95 was 1,438.0 ms / 6,495.7 ms on v1.0.3 (one timeout) vs 2,129.2 ms / 8,163.7 ms on the candidate (four timeouts), including a 481.2 s host stall on one short-ride request that flagged the time budget and still returned a valid partial option. The source GTFS check matched all 300, 304, 305 and 294 returned bus legs across 396 distinct trips and 334 platforms (298, 302, 305 and 294 approximate).

### Windows and browser checks

- The unchanged v1.0.3 suite passed 1,185 tests in 468.816 seconds on its successful rerun. The candidate passed 1,214 tests in 240.512 seconds. The 29 additions comprise 28 routing and validation tests plus a release check for the blank observation sheet. The launcher confirmed a local bus schedule, shapes and walking graph. Metro remained unavailable.
- All 23 synthetic release evaluators produced identical output on two runs, with 329 fixture rows per pass. All nine local fault scenarios, four loopback UI suites and 28 supplemental Edge fixture scripts passed. The Chrome and Edge matrix passed its 24 combinations of six widths from 320 to 1920 pixels, two themes and two browsers. These fixtures exercise software behavior only.
- With the authorized indexes, both versions returned six alternatives for a two-pin journey at 1440×900 and at an emulated 390×844 touch viewport. The leading option in each view showed a matched bus shape and two mapped walks. Both searches were partial. The tests verified every option, switched to an alternative, and checked that a new map point cleared an unsuccessful place lookup. Both views showed ten nearby choices and opened the selected stop's timetable. The eight paired captures of pins, journey, nearby choices and board were identical. These checks recorded no external page requests, page errors or location calls.
- A separate replay used the C11 platforms and a one-minute deadline because the form has minute precision. Both versions kept three late options for review with no recommendation. Both captions indicated partial search. The candidate's explanation also said that an unchecked option might meet the deadline, on both desktop and touch. The benchmark retained the original one-second deadline.
- A separate CMD check recreated both case manifests and method locks byte for byte. Neither the UI replays nor the reproducibility checks contribute observations to the performance table.

## Decision and remaining limits

**Suitable for offline review.** All final requests were bounded, and the demand mix, operator performance and street conditions are unknown. High tail latency on dense or transfer requests and possible loss of shape detail remain open. The routing output is a planning estimate.

Keep local indexes, original GTFS, detailed case sheets, raw results, screenshots and observations outside the [source inventory](../TREE.txt). The [notices](../THIRD_PARTY_NOTICES.md) record third-party terms. Mixed-feed redistribution rights are unresolved. A later live test requires an approved permissions check and a bounded collection plan. A commuter study requires separate consent and real measurements. Neither is part of this review.
