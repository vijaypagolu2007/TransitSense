# Changelog

## 1.0.4 · Offline commuter validation (proposed)

- Prefer plausible dated departures in a dense shortlist, including calendar exceptions, overnight service and usable headway windows. Preserve strict walk and stop evidence.
- Preserve eligible exact platforms across a crowded SQL search. Check the first verified bus pair before optional walks, including journeys with pins. If selected stops have no direct option, check an allowed same-stop change early. Disclose an incomplete search when only late options were checked.
- Reduce unrelated timetable reads at busy stops and skip unrelated geometry during the first place lookup on the audited bundled map.
- Add a repeatable 20-request comparison, source GTFS and directed walking checks, synthetic schedule differential, recovery controls and a blank commuter observation form. Live collection and field observations remain pending approval.

## 1.0.3 · Routing reliability (proposed)

- Preserve chosen platform identities and compare access, transfer and egress times consistently, including unverified endpoint allowances.
- Prioritize possible connections in crowded areas and skip impossible walking changes before spending a graph search.
- Keep usable bus options when optional data is unavailable. Report incomplete graph searches, share a time limit across Automatic passes and support cancelling an in-progress lookup.
- Mark approximate timetable times in the journey display. On new imports, validate supported route types, honor directional pedestrian restrictions and retain applicable transfer rules from clipped parent stations.
- Add a reproducible, local-only evaluation against independently checked timetables and walking edges. The comparison covers a bounded sample with no metro service data or observed arrival measurements.

## 1.0.2 · Nearby bus stops and map-pin journeys

- Removed manual latitude and longitude entry from Advanced. Place search, map pins and keyboard selection remain available.
- Nearby stop search now lists indexed stops by straight-line distance and shows a mapped walk only when the graph supports it. Selecting a stop opens its scheduled departures.
- Automatic compares scheduled bus journeys with mapped walks at either end and direct walks for eligible pins or places. The map distinguishes walks from bus shapes, and the journey summary includes leg distances where available, estimated durations and total time.
- Fixed stale search messages, results hidden after a mobile tap and valid journey replies lost when switching tabs. Failed or partial searches now explain the relevant limits and suggest a next step.

## 1.0.1 · Journey planning improvements

- Automatic schedule comparison preserves bus and metro stop identity, checks additional directed walking candidates and ranks by total time. Missing access, missing indexes, incomplete searches and missed deadlines have distinct explanations.
- From/To search, one keyboard-accessible map picker, optional filters under Advanced, a wider collapsible desktop planner and a mobile bottom sheet.
- Light local streets by default, off-coverage indication, viewport-aware reset and route focus. Online tiles are opt-in. No GPS request.
- Activity replaces Agent navigation. Existing assistant actions are in a modal drawer with explicit profile loading and optional Gemini. Existing saved data formats are unchanged.
- Added a synthetic demo, routing regressions and a Chrome/Edge matrix. No timetable, private interchange, credential, font or new third-party bundle is included.

## 1.0.0 · First source release candidate

This candidate establishes the public version number for the existing Hyderabad application. Vijay Pagolu’s original application code is available under the [MIT licence](LICENSE). See [third-party notices](THIRD_PARTY_NOTICES.md) for separate terms.

### Included

- Local timetable routing, exact stop boards, metro schedules and optional mapped walking transfers.
- Browser map with bundled street geography, optional online tiles and selected-route observations.
- Saved preferences, derived check history, foreground commute watches, departure comparisons and hypothetical delay scenarios.
- A read-only saved-commute assistant with optional Gemini tool selection, separate exact-stop tools and a local command-line interface.
- Windows launch and readiness checks, local index builders and private preference management.

### Source packaging

- Removed built-in bus and metro interchange pairs. Private local configuration is optional and the distributed example uses fictional stops.
- Kept private exports exclusive on Windows using a same-directory rename so the operation also works when creating hard links is restricted.
- Kept the application at the repository root with separate notices and provenance for third-party assets.
- Excluded downloaded transit data, private memory, provider captures and internal evaluation material.
- Replaced archive-dependent release checks with reproducible synthetic evaluations and a source audit. See the [release review](RELEASE.md) for the measured scope, counts and remaining limitations.

No current service availability, real-world ETA performance or public deployment readiness is established by this release.
