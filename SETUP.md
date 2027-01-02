# Windows setup for TransitSense Hyderabad v1.0.4

For the offline review using existing read-only data, follow the [validation protocol](docs/validation_protocol.md). No downloads or provider keys are needed for those checks.

Use **Command Prompt** in the project root, where `START.cmd`, `scripts` and `transitsense` sit together. Keep the working copy in a private folder that you can write to. Run [source checks](README.md#verify-a-clean-source-copy) on the clean copy before creating indexes, environments or memory.

## 1. Check Python

Install Python 3.11 or newer with SQLite and make `python` available on PATH. Reopen Command Prompt after installation.

```cmd
python --version
python -B -m transitsense --version
python -B -c "import sqlite3; print(sqlite3.sqlite_version)"
```

The ordinary console, timetable builder and Gemini adapter use the standard library. A virtual environment is optional. Only the walking graph build below needs an extra Python package.

## 2. Choose one schedule source

Read [data sources](DATA_SOURCES.md) and [third-party notices](THIRD_PARTY_NOTICES.md) first. Acquire only data you have permission to use. The examples create a new local installation under `.transitsense\schedules`. Stop the server before building indexes.

**Use matching local ZIPs.** Replace the two paths with the authorized, unmodified archives identified in [the source table](DATA_SOURCES.md#schedule-archives). Pass both paths to prevent either download.

```cmd
python -B -m scripts.setup_pinned --output ".transitsense\schedules" --bus-zip "C:\feeds\tgsrtc.zip" --metro-zip "C:\feeds\metro.zip"
```

**Or download both pinned ZIPs.** This command explicitly contacts the community archive host.

```cmd
python -B -m scripts.setup_pinned --output ".transitsense\schedules"
```

Both options compare SHA-256 before building bus and metro schedule indexes, matching route geometry databases and a local `sources.json`. Setup refuses an existing output directory. For a repeat build choose a new directory and update both schedule and shape paths below. A changed archive or redirected URL requires investigation. Keep the digest checks in place.

**Bus only, with a compatible local GTFS ZIP.** If you have only bus data, use these commands instead. The launcher requires a populated `feed_version` in `feed_info.txt`. The second command is optional and requires shapes in the same archive. These individual builders can replace their selected output files, so start with new directories. This path records the archive hash without requiring the pinned release digest.

```cmd
python -B -m transitsense --index-dir ".transitsense\schedules\index" index bus --zip "C:\feeds\tgsrtc.zip"
python -B -m scripts.build_shape_index bus --index-dir ".transitsense\schedules\index" --shape-dir ".transitsense\schedules\shapes" --zip "C:\feeds\tgsrtc.zip"
```

## 3. Select this copy's directories

Run this block **each time you open a new CMD window**. Set all three variables even if optional data is absent. This keeps selection within the current copy.

```cmd
set "TRANSITSENSE_INDEX_DIR=%CD%\.transitsense\schedules\index"
set "TRANSITSENSE_SHAPE_DIR=%CD%\.transitsense\schedules\shapes"
set "TRANSITSENSE_WALK_DIR=%CD%\.transitsense\walk"
python -B -m scripts.doctor
.\START.cmd --check
```

The launcher prioritizes `--index-dir`, `--shape-dir` and `--walk-dir` over their respective environment variables. For each unset path it can discover indexes in local and nearby older release directories. Doctor checks configured paths or fixed local defaults. Neither readiness check downloads data or proves that a timetable is current.

| Readiness result | What it enables |
| --- | --- |
| Bus schedule ready | Launch, exact bus stops, timetables and departure boards |
| Metro schedule ready | Metro timetable searches |
| Shapes ready | Published route geometry where a leg aligns with its shape |
| Bus schedule and graph ready | Bus point journeys and mapped walking |
| Both schedules and graph ready | Direct point journeys by either mode. Changing modes also requires local interchange settings. |

## 4. Optional walking graph

The bundled display map cannot serve as a routing graph. To build a separate graph, use a Python environment that supports the `osmium` package. This example installs it in a local virtual environment, then downloads the current canonical Telangana extract and records its digest and timestamp basis.

```cmd
python -m venv .venv
call .venv\Scripts\activate.bat
python -m pip install osmium
python -B -m scripts.build_walk_index --refresh
python -B -m scripts.doctor --require-bus-points
```

For an offline build with the dependency already installed, replace the build command with `python -B -m scripts.build_walk_index --pbf "C:\feeds\telangana.osm.pbf"`. This requires the exact digest in [walking.py](transitsense/walking.py). The graph builder replaces `walk.sqlite3` on success. Select a fresh walk directory to keep an older graph. To check both modes and shapes together use `python -B -m scripts.doctor --require-multimodal --require-shapes`.

New builds record the walking direction policy. Older graphs remain readable but may lack checks for directional access restrictions and moving stairs. Rebuild from an authorized source in a fresh directory to apply them. The builder does not determine wheelchair suitability or verify crossings.

Rebuild a schedule from its authorized archive to apply new checks for conflicting transit modes and transfer rules on stations outside the geographic clip. Existing files are never migrated at lookup time.

## Optional interchanges

Skip this section to keep bus and metro changes disabled. The launcher checks data readiness separately.

For a private installation, create `.transitsense\interchanges.json` under the project root. Git ignores this file. Use [interchanges.example.json](interchanges.example.json) as a format reference only. It uses fictional bus ID `B1`, metro ID `M0` and a reserved example URL. The planner never reads the example automatically.

For each verified facility, choose exact boarding points in your authorized local indexes. In CMD run this once per ID. Paste the exact identifier without quotes or extra spaces.

```cmd
python -B -c "import hashlib; print(hashlib.sha256(input('Exact stop ID: ').encode('utf-8')).hexdigest())"
```

Use a regular, unlinked UTF-8 JSON file up to 16 KiB. Supply an array of one to eight distinct pairs. Each object must contain exactly four string fields without surrounding whitespace or control characters.

| Field | Value |
| --- | --- |
| `bus_stop_sha256` | 64 lowercase hexadecimal characters from the bus ID |
| `metro_stop_sha256` | Same calculation for the metro ID |
| `facility` | A printable name of 1 to 120 characters |
| `source` | A station reference under `https://ltmetro.com/stations/` with one slug of 1 to 100 lowercase ASCII letters, digits or hyphens and an optional trailing slash. The fictional fixture uses `https://example.invalid/facility`. |

Each new mixed search rereads the file. A missing or unreadable file, invalid row, duplicate field or pair, or unmatched stop disables all changes between modes. Check `coverage.interchanges_configured` and the response notes. Each match still requires a mapped pedestrian path and compatible timing. No nearby stop is substituted. Remove the private file to disable changes on subsequent searches. Keep all local data outside the source package.

## 5. Start and stop

```cmd
.\START.cmd
```

Open [http://127.0.0.1:8765/](http://127.0.0.1:8765/) after the server starts. Use the exact loopback address shown. If the port is busy, try `.\START.cmd --port 8766` and use the new port. Press **Ctrl+C** to stop.

New profiles use bundled local streets. Enable online tiles only via **Settings → Prefer online street map**. A previous explicit choice persists per origin. Keep live controls, watch and external model calls off for offline use. See [privacy details](SECURITY.md).

## 6. Optional Gemini

Use a compatible Gemini model with function calling and an authorized key. Set `GEMINI_API_KEY` and `GEMINI_MODEL` in the server process environment before launch. No SDK or environment file is required. In a private CMD window, the following prompts keep the literal key out of the command itself. **Input is visible on screen.** Avoid screen sharing and terminal recording.

```cmd
set "GEMINI_API_KEY="
set "GEMINI_MODEL="
set /p "GEMINI_API_KEY=Gemini key (visible): "
set /p "GEMINI_MODEL=Model ID beginning with gemini-: "
.\START.cmd
```

Choose **Use Gemini (optional)** in the saved automatic commute assistant. Provider terms, quotas and charges may apply. The separate exact-stop Gemini tools can send identifying journey details. See [security](SECURITY.md) before use. After stopping, close this CMD window or clear both variables.

```cmd
set "GEMINI_API_KEY="
set "GEMINI_MODEL="
```

## Troubleshooting

- **Missing bus schedule** is expected on a clean source copy. Confirm the selected directory contains `bus.sqlite3` and keep the same CMD window for setup and launch.
- **Busy** means a database changed or a SQLite sidecar was present. Close writers and retry. Never remove active journals or WAL files manually.
- **Incompatible or unreadable** calls for checking the selected paths and rebuilding from trusted input in a fresh directory. A shape database must match its timetable.
- **No matching journey** can reflect the date, platform, service calendar, data coverage or search limits. Try a date covered by the local data.
- **No current evidence** may mean stale reports, a mismatched feed version or insufficient identity information. The schedule remains a separate source.
