# Third-party notices and data terms

The [MIT licence](LICENSE) covers only original TransitSense code by Vijay Pagolu. Copyright (c) 2026 Vijay Pagolu. Third-party code, external assets, map databases, transit data and service content retain their separate terms.

The inherited source records below date to 25 December 2026. No external terms or services were rechecked during offline release verification. Upstream terms,
permissions and APIs can change; review them again before redistribution or
deployment.

## Bundled third-party materials

### MapLibre GL JS

The three browser distribution files in `transitsense/web/vendor/` are
unmodified MapLibre GL JS **5.7.3** assets. Its BSD-3-Clause licence, and
upstream notices for Mapbox GL JS, glfx.js and d3-color portions, are included
in [vendor/LICENSE.txt](transitsense/web/vendor/LICENSE.txt). The local
CSS, CSP JavaScript, CSP worker and licence file each match the bytes in the
official [5.7.3 npm tarball](https://registry.npmjs.org/maplibre-gl/-/maplibre-gl-5.7.3.tgz).
The upstream [tagged licence](https://github.com/maplibre/maplibre-gl-js/blob/v5.7.3/LICENSE.txt)
is also available. Preserve these files and notices together when redistributing
the application; no upstream endorsement is claimed.

### OpenStreetMap geographic database

The bundled
[`hyderabad.geojson`](transitsense/web/basemap/hyderabad.geojson) is a
modified, standalone geographic database from OpenStreetMap, licensed under
the [Open Data Commons Open Database License 1.0](https://opendatacommons.org/licenses/odbl/1-0/).
Credit: **© OpenStreetMap contributors**.
See [OSM copyright](https://www.openstreetmap.org/copyright) and the
[attribution guidelines](https://osmfoundation.org/wiki/Licence/Attribution_Guidelines).
The complete [ODbL text](transitsense/web/basemap/ODbL-1.0.txt),
[database provenance and exact hashes](transitsense/web/basemap/SOURCE.json),
and [extraction instructions](transitsense/web/basemap/README.md) accompany
the derivative. The GeoJSON bytes match the recorded SHA-256; this is real
public geographic context, not a user location history.

The database was derived from the dated
[OSM France Telangana extract](https://download.openstreetmap.fr/extracts/asia/india/telangana-latest.osm.pbf),
filtered/clipped/simplified and compacted using the bundled developer scripts.
The source URL changes over time. The manifest records the upstream
Last-Modified timestamp and the source SHA-256 digest. The retrieval time
is unknown. This release includes the derivative and excludes the raw PBF. Keep the derivative, licence and provenance
accessible together and preserve visible map credit. Distribute modified
versions of this geographic database under the same ODbL terms; these
conditions do not independently license the unrelated application software.
An optional walking graph generated locally from OSM requires corresponding
ODbL obligations if separately redistributed. Do not include that generated
SQLite graph in this source release.

## Runtime services and locally generated data (not bundled)

### TGSRTC static schedules

Sources: [official TGSRTC static-data terms](https://www.tgsrtc.telangana.gov.in/open-data),
[India_GTFS Telangana catalogue](https://github.com/reclaimchennai/India_GTFS/blob/main/telangana/README.md),
[underlying community combined data](https://github.com/reclaimchennai/tgsrtc).
For local use with that feed, retain the credit **Contains data provided by TGSRTC.** Also credit reclaim.city/India_GTFS,
Open Data Telangana and OSM/OSRM for the combined feed's documented sources.

The official TGSRTC data page permits reuse and redistribution of the
operator's published static material, subject to its conditions, including
source attribution, accurate representation, no implied endorsement and
other applicable terms. It expressly excludes sensitive/private and
third-party protected material. This does not itself license every record
in a separate community runtime feed.

The actual statewide community `tgsrtc.zip` catalogue entry says no
source licence is stated, while the underlying combined community repository
declares ODbL 1.0 for data. Because the prototype uses a mixed-origin packaged
feed, this release does not assume a blanket redistribution permission.
Each user may acquire the source under its current applicable terms and
generate the local index and exact-shape sidecar. Do **not** commit the raw
archive, extracted GTFS files, shape sidecar or generated bus SQLite database.
Resolve the source-specific permissions before redistributing them.

### Hyderabad Metro schedules and advisories

The [India_GTFS Hyderabad Metro catalogue entry](https://github.com/reclaimchennai/India_GTFS/blob/main/telangana/README.md)
describes the prototype's metro feed as an **unofficial** community compilation
of operator timetables/headways and OpenStreetMap station/track data, with
ODbL for the OSM-derived material. The separately published
[official HMRL static-data terms](https://hmrl.co.in/open-data/) grant
conditional use and require the attribution **Contains data provided by
Hyderabad Metro Rail Ltd.** when using HMRL-provided data. Do not misrepresent
the selected community package as an official HMRL GTFS release. Credit the
operator and reclaim.city, and OSM where relevant. No official endorsement
is implied.

The community metro service-alert feed mirrors operator notices; it does not
provide verified trains, live train location or live arrival times. Keep the
metro archive, schedule/shape indexes and raw alerts outside the repository.

### Live bus/metro feeds

The [India_GTFS live-data terms](https://github.com/reclaimchennai/India_GTFS#terms-for-live-data)
permit use of the service, request server-side caching and a 15–30 second
polling interval, and require operator/reclaim.city credit. They expressly
distinguish raw positions owned by operators from the service's own openly
licensed traffic-speed data. Permission for storing, publicly republishing
or selling raw operator positions is **not** provided by the service on the
operator's behalf.

Credit: **Live bus data: TGSRTC, via [reclaim.city](https://reclaim.city/)**.
Hyderabad Metro mirrored advisories via reclaim.city, from the operator's
published notices. The local console shares a short server-side cache and
only displays selected-route, fresh, identity-free observations after
explicit opt-in. No raw source snapshot, stable vehicle ID, trip-match
history, driver data, location history or raw notice is included in the
distributed project. The map is not a public intermediary for these feeds.
Do not host/redistribute the live positions or increase polling load without
reviewing provider and operator permissions first.

### OpenFreeMap online street context

New profiles use the light bundled OSM snapshot. Only after an explicit Settings opt-in does the online map request tiles from the
[OpenFreeMap service](https://openfreemap.org/). Attribution on the map
follows its [quick start](https://openfreemap.org/quick_start/) credits for
OpenFreeMap, OpenMapTiles and OpenStreetMap. See the
[current service terms](https://openfreemap.org/tos/) and
[privacy policy](https://openfreemap.org/privacy/). An integrator must meet
the service's age/authority requirements. Automated collection is prohibited
outside its stated offline-download terms; this app does not scrape or
bundle the provider's tiles. The bundled default and fallback is the separate ODbL
database above. Standard tile requests may reveal the displayed map extent
and normal network metadata to that provider; choose the local-only map
option to avoid those requests. The online service may be changed or
withdrawn without notice.

### Other optional tooling

Python's standard library runs the local core. Optional developer-only
tools (e.g. GDAL to build the geographic database, pyosmium for the walking
graph, Playwright and Node for QA) are not bundled. Obtain them from their
own distribution channels and follow their licences. Gemini is an optional
externally hosted model service used only with a separately supplied key and
explicit request; its service terms and usage limits remain separate from
this repository. No third-party credential, API key, or model data is
included.
