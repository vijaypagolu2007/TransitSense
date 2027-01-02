# How TransitSense builds a commute answer

TransitSense runs on one computer. The browser sends an action to a local Python service. The service validates the requested scope, recomputes the applicable options and returns structured results. The browser renders the options, evidence and limits. The command-line entry point uses the same underlying Python modules.

## From a search to a decision

| Step | Implementation under `transitsense/` | Contract |
| --- | --- | --- |
| Receive a request | `web/`, `webserver.py`, `console.py` | Serve known assets, check the request token and validate the action's fields. |
| Resolve endpoints | `places.py`, `point_catalog.py`, `access_points.py` | Keep named features, selected coordinates, nearby stops and mapped access suggestions distinct. |
| Find departures | `gtfs.py`, `routing.py`, `stop_board.py` | Read local calendars, dated runs, stop order and boarding rules. Preserve time windows for applicable frequency service. |
| Check connections | `walking.py`, `multimodal.py`, `auto_walking_transfer.py`, `point_bus_auto.py` | Use directed walking paths and mode-specific search limits. Include transfer time and access allowances. |
| Draw a journey | `shape_geometry.py`, `map_geometry.py`, `web/map.js` | Use scheduled geometry only when the sidecar matches the schedule and the ordered stops align. Otherwise show indexed stops. |
| Check optional evidence | `live.py`, `source_health.py`, `map_snapshot.py`, `evidence.py`, `stop_board_live.py` | Validate source time, version and identity at the level needed for each claim. |
| Compare alternatives | `decisions.py`, `auto_transfer_decisions.py`, `point_decisions.py` | Keep deadline fit, evidence quality, reported disruption and incomplete search visible. |

### Why two similar journeys can differ

**Automatic** sends a local `recommend` request. Every selected stop ID must match its indexed coordinate and mode. A different stop at the same coordinate cannot silently replace it. Without a graph only exact coordinates are eligible. With a graph, directed walks may reach other stops. Unfiltered searches with a pin or place check a direct walk up to 5 km before the transit search. Pins may snap within 60 m, indexed boarding and alighting stops within 30 m. Only verified directed edges are drawn. Elapsed time includes an allowance for undrawn endpoint gaps.

The schedule pass shortlists up to 30 directional stops within 1.8 km per mode and endpoint. If the 5,000-row geographic scan overflows, a selected platform can still be checked by its exact key under the same eligibility rules. A pin cannot use an arbitrary prefix. Both cases retain the partial flag.

In a dense cluster the first two positions stay reserved, including an eligible selection. When the opposite endpoint is an exact stop, the remaining candidates can move up for a plausible direct trip. The hint checks ordered occurrences, active service days, pickup and drop-off, and scheduled or headway windows. It prefers the first two hours over later service. A distance lower bound can demote a missed boarding but cannot supply a walking path. Every candidate still needs dated service and a valid exact identity or an independently checked walk. The pass retains up to five access and five egress candidates per mode, with eight path attempts per side or 16 when only one mode is available. Its limits are 36 schedule checks and 40 walks.

In a bus-only Automatic search, the first verified boarding and alighting candidates are checked together before optional walks. Access time determines boarding readiness. Egress time counts toward arrival and the deadline. Two selected stops need exact IDs, coordinates and directional eligibility for a zero-length connection. If they have no direct option and changes are allowed, their same-stop transfer check can also run before optional walks. It requires matching transfer IDs, compatible stop times and the full change buffer.

The planner then resumes each endpoint search with its own remaining path allowance. The schedule pass skips pairs already checked for that kind of service. Other candidates still compete on arrival time. If the shared deadline intervenes, the planner keeps proven options and reports the incomplete search. A pin still needs a mapped path or an exact indexed coordinate.

The hint reads matching stop pairs before trip details. The early direct scan reads all boarding occurrences for the qualifying trips in bounded batches. A same-stop transfer still needs both endpoint scans because either trip alone may serve just one endpoint. The [offline protocol](docs/validation_protocol.md) compares the result with source timetables and separately computed directed paths.

**Nearby stop discovery** uses the bus index for geographic matches with stop times. The departure board requests optional walking evidence in the same `nearby` lookup. Missing, changing or disconnected pedestrian data leaves geographic results available. Boarding eligibility and scheduled departures are checked separately for the selected stop.

The first named-place lookup checks the bundled map digest before using its known feature order to skip road and rail geometry. Any other file uses the full GeoJSON decoder. Both paths share the same point validation, polygon anchors and deduplication.

With bus, walking and changes enabled, a separate pass also checks up to three stop pairs and 24 graph routes. Different-stop bus changes sample fixed departures within two hours and arrivals within four hours of reaching the first stop. Direct and same-stop searches use a 24-hour departure horizon. Automatic compares up to six distinct options by conservative arrival, changes and walking time including gap allowances. An option must meet the deadline at its latest bound to be recommended. Walking changes use the graph’s elapsed time before display rounding, plus the required transfer buffer.

**Time limits.** Both Automatic passes share a soft eight-second deadline in `search_limits.py`. After the first direct and same-stop checks, the planner can defer further same-stop pairs to leave time for walking changes. Schedule reads use a per-connection transaction and cache at most 60,000 stop times per search. For busy fixed schedules a two-hour first pass can finish early only when later arrivals cannot displace any retained option or reserved class. The initial scan defers first legs arriving beyond the cutoff. On widening, later express trips can overtake earlier trips. The search skips previously checked pairs and keeps the same time and check limits. Frequency templates retain the full scan. Incomplete searches remain labeled, including graph limits.

The local browser opts in to ending read-only searches when its connection closes. The server probes between operations and during SQLite execution. SQLite busy waits are bounded independently. To preserve verified shapes on already ranked journeys, all returned legs share up to half a second of additional matching time. This cannot resume routing, extend database lock waits or override an enclosing deadline or cancellation. A final scope check, option labels, geometry fallback and response encoding can also add time. No journey or point cache survives the request.

**Bus + walk · delay tests** begins with two points and is temporary and schedule-only. It considers direct trips and a single walking change between bus stops. It checks up to three stop pairs and 24 graph routes with a soft 15-second budget. A cap may leave feasible options undiscovered. The original points stay fixed. Endpoint gaps count toward time but are left out of the drawn walking path.

**Automatic bus commutes** begin with exact selected bus stops. They support saved searches, deliberate live checks, remembered summaries and an assistant scoped to one revision. Mixed-mode point journeys have separate rules and need both schedules and a walking graph. A stop board instead asks which services depart one specific stop.

The mixed-mode pilot reads an optional private interchange list per search. It matches SHA-256 fingerprints against local stop IDs within the search budget. Missing, malformed or unmatched configuration disables mixed transfers while direct options remain available. A matched pair still needs a directed pedestrian route and sufficient transfer time. No name or proximity fallback is used.

### What a current check can change

A selected-route marker needs a fresh, compatible source association. A more specific trip-level decision also checks the dated itinerary and the relevant occurrence. For example, a matching provider cancellation can rule out a sampled run. A bus observed on the same route cannot establish whether that run will arrive. Missing or expired evidence returns to an unknown state.

Departure advisors compare schedule samples against a fixed deadline. Hypothetical delay comparisons adjust bus arrivals while retaining published onward departures. Neither workflow predicts delays. Foreground watch sessions refresh eligible checks only while active. They end by departure or the session limit and provide no background notifications.

## Storage and retrieval

The launcher checks configured SQLite schedules, shape databases and the separate pedestrian graph before starting. It does no indexing. The browser uses local storage for appearance and street map preferences. The private memory database contains separate tables for different saved journey types.

For automatic bus commutes, `auto_commutes.py` caps storage at 50 profiles and 20 derived checks per revision. Comparisons require compatible scope, including the saved revision, dates, sources and candidate set. A historical result cannot establish present availability.

The read-only assistant in `commute_agent.py` retrieves preferences, the current check or remembered history according to the selected focus. Optional Gemini function calls can order those reads. The controller retains authority over the profile, date, live flag and answer. It validates each call, permits up to four model calls and completes required retrieval locally if the model is unavailable, rate-limited or invalid. The separate `agent.py` free-text workflow has a different disclosure boundary.

See [security and privacy](SECURITY.md), [data coverage](DATA_SOURCES.md) and [release checks](RELEASE.md).
