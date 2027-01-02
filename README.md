# TransitSense Hyderabad · v1.0.4 candidate

TransitSense compares scheduled bus journeys and mapped walks in Hyderabad for a departure time and an optional arrival deadline. Metro requires a separate timetable and was unavailable for this review. You can check a stop board, inspect a mapped walk between buses, and revisit a saved commute. A local Python service runs the planner and opens its data to a browser on the same computer.

**New in v1.0.4** · In dense areas, Automatic uses the requested date and departure time to prioritize plausible connections. It preserves an eligible selected platform when the nearby scan overflows. With the bus schedule alone, it checks the first verified stop pair before trying extra walks. A late result now explains when an unchecked alternative could meet the deadline. A partial search can still miss a faster or feasible journey.

The source includes a street map. To run the planner, build a local bus timetable index from separately acquired data. Mapped walks require a local walking graph. No Gemini key is required. This single-user prototype has no verified real-world arrival accuracy or public hosting assessment.

## Start on Windows

Use Python 3.11 or newer with SQLite. Open Command Prompt in the folder containing `START.cmd`. [Setup](SETUP.md) covers authorized local archives, pinned downloads, optional walking data, and Gemini. After building the indexes and setting all three data directories in that window, run these commands.

```cmd
.\START.cmd --check
.\START.cmd
```

Open [http://127.0.0.1:8765/](http://127.0.0.1:8765/) and press **Ctrl+C** in the terminal when finished. A missing bus index stops the launcher. It never downloads schedules for you.

**Map privacy** · New profiles start with light, local OpenStreetMap streets even in dark mode. Online tiles require **Settings → Prefer online street map**. A previous explicit choice persists for this browser origin. Reset map fits the route or Hyderabad, not your location.

## Try a journey

1. Search **From** and **To** and choose a local place, bus stop or metro station. To use a pin, focus the field, choose **Pick From/To on map**, then tap or pan with the arrows and press Enter. Escape cancels. A place anchor is not a verified entrance.
2. Set **Leave & arrive by** in IST. Choose **Check journey**. Automatic compares scheduled trips and, for a pin or place, direct mapped walks up to 5 km. Total time includes waits, walking, changes and any allowances for station access or gaps between points and the mapped path. The map leaves those gaps undrawn. Use **View details** for timing, evidence and limits. You can inspect a late option even when none meets your deadline.
3. **Advanced** holds Bus only, Metro only, direct-only and the separate exact-stop, saveable point and delay-test tools. Automatic is temporary. Without a walking graph, select exact indexed endpoints. Missing schedules disable their mode. A bus–metro change requires [private configuration](SETUP.md#optional-interchanges), a directed mapped path and enough time.
4. Open **Saved** for stored journeys, explicit checks and foreground watches. **Activity** shows the selected trip, watch status, available past evidence and separate synthetic replay. The bottom-right assistant opens without requesting data. **Load** reads local auto commutes. Gemini is optional; read [what each action shares](SECURITY.md).

For a nearby stop, open **Bus stop departures → Find stop near a map point**. Select a pin to see up to ten indexed stops within 1.8 km. The list shows straight-line distances, plus mapped walking estimates where a directed path was verified. Select a stop to see its published departures. The walking estimate on this board excludes the gaps at the ends.

A partial search is not evidence of absent service. Check the date, departure, direction and exact stop. Where supported, try a mapped access suggestion. Its gap to the original landmark is excluded. Observed vehicles do not verify a trip or ETA.

## Synthetic demo (no transit downloads)

Run `python -B scripts/verify_101_browser.py --demo` and open the printed loopback URL in a fresh private window. Select **Indexed bus stop** for both **Beta** and **Gamma**. On 25 December 2026 at 08:00 IST, expect 20 minutes total, arriving at 08:20. Set an 08:15 deadline: no recommendation. Clear the deadline and depart at 08:02: the fixture has no later eligible departure. Press Ctrl+C to stop. The temporary schedules and simulated provider responses are fictional.

To compare walks and a configured interchange, run `python -B scripts/verify_101_browser.py --demo-places` instead. Choose **West Hall → East Court** at the same time. **View details** compares two direct bus rides with mapped walks (27 and 41 minutes total) and one bus–metro change (60 minutes). This uses the fictional example interchange, not private settings. Neither demo requires Playwright.

## Verify a clean source copy

Run these checks before generating local data. The full regression suite also requires Node.js on PATH for JavaScript tests. Use a standard Python build with assertions enabled. The checks use synthetic inputs for transit and memory, plus bundled assets.

```cmd
python -B -m unittest discover -s tests
python -B -m scripts.verify_release
python -B -m scripts.audit_release
```

The [v1.0.4 evaluation](docs/validation_report.md) compares 20 fixed requests with the previous release. See the [Windows validation protocol](docs/validation_protocol.md) for reproduction, live-data limits and the [blank commuter observation form](docs/commuter_observation_template.md). Metro was unavailable and no passenger arrivals were observed. Earlier [v1.0.3 results](RELEASE.md#local-routing-evaluation) and [v1.0.2 browser checks](RELEASE.md#real-index-validation) remain available.

## Further reading

- [Architecture](ARCHITECTURE.md) explains how the planner, evidence checks and saved history interact.
- [Data sources](DATA_SOURCES.md) describes coverage, provenance and limits.
- [Security and privacy](SECURITY.md) covers network requests, stored data and reporting.
- [Changelog](CHANGELOG.md) summarizes the changes since the first source release.

## Development and licence

Vijay Pagolu developed TransitSense with assistance from ChatGPT and Codex. The application uses custom geometric icons drawn directly in SVG. See the [release review](RELEASE.md) for provenance checks and their limits.

The [MIT licence](LICENSE) covers only original TransitSense code by Vijay Pagolu. Copyright (c) 2026 Vijay Pagolu. Third-party code, external assets, map databases, transit data and service content retain their separate terms.

[Third-party notices](THIRD_PARTY_NOTICES.md) cover the bundled MapLibre assets and OpenStreetMap database separately. Map data © OpenStreetMap contributors. Live bus data credit goes to TGSRTC via reclaim.city.
