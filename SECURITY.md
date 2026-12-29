# Security and privacy for local use

Run this single-user prototype on a trusted computer. Keep the server on **127.0.0.1**. Do not forward its port, share it through a tunnel or place it behind a public proxy. The app lacks user accounts and isolation between people on the same machine.

## What can leave the computer

| Action | Recipient and disclosure |
| --- | --- |
| Open the browser console | A fresh profile loads only local assets and state. Opening the assistant issues no request. If **Prefer online street map** was explicitly enabled, OpenFreeMap can receive the displayed area and normal connection metadata on subsequent loads. |
| Download schedules or rebuild the graph online | The community archive host or OSM extract host receives the request. Supplying both matching ZIPs and the exact local PBF avoids these downloads. |
| Request live evidence or start a watch | The Python service requests community transit feeds from reclaim.city. Watches can repeat requests while active. Current coordinates can appear in the local browser. |
| Enable Gemini on a saved automatic commute | Google receives model requests with constrained tool choices and compact derived states, counts and flags. The controller excludes saved names, coordinates, stop and trip identities, exact departure times and raw records from these facts. |
| Use **Exact-stop Gemini tools** or command-line `ask` | Free text and tool context can reach Google. The browser's exact-stop workflow can include the saved name, endpoint IDs, mode and departure even if the extra question is blank. |

For a local-only session use a fresh profile or one with **Settings → Prefer online street map** off. Leave live, watch and model actions off. The automatic recommendation action accepts none of those requests and never saves a trip. The preference is stored per browser origin and may reset after clearing site data or changing port. CLI commands such as `feed`, `routes`, `metro`, `metro-catalog` and legacy `check` use the network. Use `check-commute --no-live` for a schedule-only saved commute check.

Keep optional Gemini credentials in a private process environment. Never put a key in source, screenshots, logs, reports or model questions. Do not share a terminal while entering it. Revoke exposed credentials with the provider.

## What stays on disk

- The launcher uses `.transitsense\memory.sqlite3` for saved preferences and derived summaries. These may reveal locations, routes, times and travel patterns. Protect that directory and its backups with account permissions. The app supplies no database encryption.
- The browser saves appearance and street-map preferences. Ordinary schedule searches do not create a saved commute. Use explicit save or remember controls for supported profiles. The legacy CLI `check` can record a derived observation when it succeeds.
- The live display uses transient source data. Keep any local diagnostic output, browser captures, generated indexes, exports and recordings out of distributed files.
- For modern saved profiles use the matching **Forget** control. With the app closed, run `python -B -m scripts.manage_local_memory --help` for single-preference export and exact legacy deletion. Exports omit history but remain private. Choose a new JSON file in a private directory outside the database directory. Forgetting a record cannot erase backups or prior exports.

## Local interface limits

The serial HTTP server checks the exact loopback host, validates the origin when supplied and requires a per-run token for API calls. It serves a fixed asset list, limits JSON bodies to 64 KiB and rejects ambiguous request framing. The token is embedded in the local page. A local process that can load that page may also call the API. Restrict access to the machine and use trusted browser extensions.

Use trusted local files and explicitly selected data directories. Stop writers before readiness checks or export. Never remove active SQLite sidecars to force a check to pass. Static scans and synthetic regressions cannot certify a deployment.

## Reporting a problem

Contact the project owner privately with the affected version, platform, expected behavior and a minimal synthetic reproduction. Remove credentials, console tokens, local paths, saved names, travel details and raw source responses before sharing anything.
