# Changelog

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
