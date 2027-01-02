# Commuter observation form

**Blank template. Collection has not been approved.** Do not fill this repository file. After a separate approval, copy the header to a new private file outside the release. Use one row per attempted leg, including a missed connection or an abandoned walk. Create a separate attempt code for each try. Keep the case key and services private.

## Blank sheet

```csv
attempt_code,case_code,leg_number,mode,service_date_ist,trip_match,stop_match,plan_saved_at_ist,scheduled_departure_ist,scheduled_arrival_ist,timepoint_basis,planned_walk_m,planned_gap_m,planned_walk_seconds,observed_departure_ist,observed_arrival_ist,observed_walk_m,distance_method,transfer_wait_seconds,leg_outcome,journey_outcome,uncertainty_seconds,exclusion_code
```

## Recording rules

1. Freeze the planned option and scheduled event times **before** travel. Keep the unrounded local times from the timetable. Use `YYYY-MM-DDTHH:MM:SS+05:30` for actual instants and `YYYY-MM-DD` for the service day. A 25:10 GTFS event belongs to the prior service day and occurs at 01:10 on the following date. Preserve this distinction. Record `exact`, `approximate`, `frequency` or `unknown` for the timetable basis.
2. Use an anonymous attempt code, the case code and a one-based leg number. Do not record a rider name, address, phone number, account, photo, vehicle number, raw location trace or stable vehicle identifier. An authorized reviewer can check the dated run, direction and stop occurrence against a separate private plan. Record `verified`, `ambiguous` or `unknown` for each match. A route number by itself is insufficient.
3. Use the same synchronized clock throughout. For a bus, departure means the bus starts moving from the boarding stop. Arrival means doors first open at the intended alighting stop. For a walk, use the first step from the planned start and arrival at the planned endpoint. Mark changed endpoints as a deviation. Record timing uncertainty in seconds. Observe only when safe.
4. Record planned mapped distance, combined unverified endpoint gaps and planned elapsed walk time separately. Record distance actually walked only when independently measured. Use `odometer`, `measured_route`, `estimated` or `unknown` for the method. Never substitute indexed length or straight-line distance. For a change, record the wait from reaching the onward boarding point to actual departure.
5. Suggested leg outcomes include `completed`, `missed`, `skipped`, `not_observed`, `diverted` and `abandoned`. Record the overall journey outcome on the last attempted leg. Leave missing measurements blank. Zero means a measured zero. Do not infer cancellation or lack of service from a missed sighting.

## Matching and analysis

Match each attempted leg once to its preselected plan. Exclude duplicate attempts, ambiguous runs or stop occurrences, unsupported frequency windows, clock failures, deviations, missed stops and missing actual events from point-error calculations. Keep their outcomes and record an exclusion code. Do not match to the closest scheduled time after observing an arrival. Report attempt, completed, eligible and excluded counts by reason, distinguishing approximate and exact timetable events.

For eligible bus arrivals compute the absolute difference in seconds between the actual door opening and the scheduled arrival, then average over those matched arrivals. Report the count and units with the mean. Keep end-to-end journey error, walk duration error, observed distance differences and provider estimate error separate. Without eligible observations report **unavailable**, never zero. Do not use a scheduled time, a simulated delay, a GPS position or a provider forecast as an actual arrival.

Retain only the minimum needed under the approved consent, access and deletion plan. Keep raw records private. Share only reviewed aggregates with sufficient group size.
