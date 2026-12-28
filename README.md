# TransitSense Hyderabad · v1.0.0

TransitSense compares published bus and metro journeys in Hyderabad with a departure time and an optional arrival deadline. You can check a stop board, inspect a mapped walk between buses, and revisit a saved commute. A local Python service runs the planner and opens its data to a browser on the same computer.

**v1.0.0 source-only release candidate for private review.** The source includes a street map. To run the planner, build a local bus timetable index from separately acquired data. No Gemini key is required. This single-user prototype has no verified real-world arrival accuracy or public hosting assessment.

## Start on Windows

Use Python 3.11 or newer with SQLite. Open Command Prompt in the folder containing `START.cmd`. [Setup](SETUP.md) covers authorized local archives, pinned downloads, optional walking data, and Gemini. After building the indexes and setting all three data directories in that window, run these commands.

```cmd
.\START.cmd --check
.\START.cmd
```

Open [http://127.0.0.1:8765/](http://127.0.0.1:8765/) and press **Ctrl+C** in the terminal when finished. A missing bus index stops the launcher. It never downloads schedules for you.

**Map privacy** · A new browser profile prefers online street tiles and may contact OpenFreeMap on first load. To avoid even that initial request, block external network access before opening the page, then clear **Settings → Prefer online street map**. The bundled map works independently of live transit checks.

## Try a journey

1. In **Explore**, choose **Bus** and **Stops**. Search for both endpoints, select the exact stops, set a departure in India time and choose **Check journey**. Use **Bus stop departures** to inspect a single stop.
2. With the optional walking graph, compare walking transfers or use **Bus + Walk (auto)** for a temporary place-to-place search. **Bus + Metro** point journeys also need the metro timetable. **Bus-to-metro changes are off by default.** Only an [explicit local configuration](SETUP.md#optional-interchanges) enables them. Direct searches remain available with the appropriate data. A nearby stop or mapped path cannot confirm a usable entrance.
3. In **Saved**, revisit supported preferences, compare sampled departures or try hypothetical delays. Eligible commute watches run only in the foreground. Remembered checks describe past evidence.
4. In **Agent**, select a saved automatic bus commute for a read-only overview, change comparison or history. Live evidence and Gemini tool selection have separate controls.

An observed bus on a route may belong to a different trip. The planner can report missing evidence, partial searches and expired observations. None of these establishes that service has stopped. Check current operator information before relying on a journey.

## Verify a clean source copy

Run these checks before generating local data. The full regression suite also requires Node.js on PATH for JavaScript tests. Use a standard Python build with assertions enabled. They use synthetic inputs for transit and memory, plus bundled assets. See [release review](RELEASE.md) for the measured results, exclusions and remaining decisions.

```cmd
python -B -m unittest discover -s tests
python -B -m scripts.verify_release
python -B -m scripts.audit_release
```

## Further reading

- [Architecture](ARCHITECTURE.md) explains how the planner, evidence checks and saved history interact.
- [Data sources](DATA_SOURCES.md) describes coverage, provenance and limits.
- [Security and privacy](SECURITY.md) covers network requests, stored data and reporting.
- [Changelog](CHANGELOG.md) summarizes the first source release.

## Development and licence

Vijay Pagolu developed TransitSense with assistance from ChatGPT and Codex. The application uses custom geometric icons drawn directly in SVG. See the [release review](RELEASE.md) for provenance checks and their limits.

The [MIT licence](LICENSE) covers only original TransitSense code by Vijay Pagolu. Copyright (c) 2026 Vijay Pagolu. Third-party code, external assets, map databases, transit data and service content retain their separate terms.

[Third-party notices](THIRD_PARTY_NOTICES.md) cover the bundled MapLibre assets and OpenStreetMap database separately. Map data © OpenStreetMap contributors. Live bus data credit goes to TGSRTC via reclaim.city.
