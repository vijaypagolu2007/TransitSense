# TransitSense Hyderabad data sources

The source tree contains the display map, its provenance and licensed rendering assets. Acquire timetables, route shapes and the pedestrian graph locally. Keep feed files, indexes, observations and user data outside the distributed source.

## Schedule archives

The [pinned setup](scripts/setup_pinned.py) uses the archive identities in [shape_geometry.py](transitsense/shape_geometry.py). These links identify the expected bytes. Availability and permission to use a source must be checked separately.

| India_GTFS community archive | Expected SHA-256 |
| --- | --- |
| [TGSRTC bus](https://raw.githubusercontent.com/reclaimchennai/India_GTFS/7058d8a6e6f339d50e9b4d04c1ee1d77c48ba0fc/telangana/tgsrtc.zip) | `11b1164914ad1d6480df7911d68a04f05e9e16788ab048547feb38343edc0c9c` |
| [Hyderabad Metro](https://raw.githubusercontent.com/reclaimchennai/India_GTFS/247d114d32f7fb19abf8d1f2ef354f28ca7ee52a/telangana/hyderabad/metro.zip) | `4a4ed2b3971d9c6ab63d2d851c04da77ba073380847272ce909b4c14d86fa2d8` |

The bus index keeps trips whose stops lie entirely within the demonstration area, roughly 17.2–17.7° N and 78.2–78.7° E. A route crossing this boundary can lose trips even if a stop falls inside it. The metro schedule is an unofficial compilation. Station, platform and direction distinctions matter. A frequency-based service may yield a window instead of a unique departure. Dates outside calendar coverage may yield no service in the index.

New bus indexes preserve station-level transfer rules for retained platforms even if the parent station is outside the clip. When provided, numeric GTFS `route_type` must be 3 for bus or 1 for metro. Invalid and unsupported values stop the import. Archives without this field still rely on the selected mode.

Pinned bytes allow repeatable indexing. They can age out of service or diverge from the current live source. A successful build or readiness check establishes no current service guarantee.

No real interchange list or stop fingerprints ship with the source. The [example](interchanges.example.json) uses fictional IDs only. Private pairs must come from authorized local indexes and independently checked facility references. Hashing an ID provides neither confidentiality nor redistribution rights. Keep the private list out of source packages. A station reference does not verify the walking path or imply operator endorsement.

## Geography and walking

Map data © OpenStreetMap contributors. The [bundled geographic database](transitsense/web/basemap/README.md) is a clipped, filtered and simplified ODbL derivative. The [source record](transitsense/web/basemap/SOURCE.json) identifies the Telangana snapshot and digests. It supports offline streets and a limited named-place lookup. A landmark anchor can fall far from the correct entrance.

The walking builder reads a separate OSM PBF and constructs a directed graph. Direction policy 2 checks directional foot and general access tags, conditional restrictions and conveying direction. A legacy index contains edges without the underlying way tags. Replaying those edges cannot establish whether they satisfy the new policy. Refreshing that graph can give it a different date from the display map. Gaps between a point and the graph are unverified. Barriers, crossings, step-free access, temporary closures and actual walking times require independent checks.

## Live reports

Live bus data credit goes to TGSRTC via reclaim.city. The local service can request status, vehicle positions and trip updates. Separate Hyderabad Metro service notices via reclaim.city describe advisories only.

- A fresh route association supports a route-level observation. It cannot establish the vehicle's exact dated run or that someone will board.
- A departure annotation needs stronger evidence for the trip and relevant stop occurrence. A provider estimate remains an estimate.
- Stale, missing or incompatible reports leave service unknown. An empty layer can reflect missing identifiers or local coverage limits.
- The separate online street map from OpenFreeMap supplies geographic context only. It can receive viewport requests even when live transit is off.

## Rights and scope

The [MIT licence](LICENSE) covers only original TransitSense code by Vijay Pagolu. Copyright (c) 2026 Vijay Pagolu. Third-party code, external assets, map databases, transit data and service content retain their separate terms. MapLibre GL JS has its own licence and the bundled OpenStreetMap derivative remains under ODbL 1.0.

See [third-party notices](THIRD_PARTY_NOTICES.md) for source credits, attribution, licence files and upstream terms. The mixed-origin bus archive and unofficial metro compilation need source-specific review before redistribution. Operator terms alone may not cover community material. Keep detailed timetable excerpts, raw positions, source recordings, route indexes and generated walking databases out of the release. Review permissions separately before changing how any service or data is used. No operator endorsement is implied.
