# Changelog

All notable project changes are recorded here. A section marked `Unreleased`
is a release candidate, not evidence of a Git tag, GitHub Release, or deployed
runtime.

## [Unreleased]

## [0.3.7] - 2026-12-20

### Added

- Read sampling periods and per-minute costs through `history` in the CLI,
  bundled Skill and local HTTP API. The sampler records storage decisions,
  rejected responses and interruptions with the existing schema v2 heartbeat.
  Old ledgers stay readable. No retrospective coverage is inferred.

### Changed

- Resolve missing local owners only on demand. Reuse attribution for the same
  connection, bound socket scans and leave ambiguous owners unknown.
- Bound SQLite contention, retain a short blocked interval for the next commit,
  and rotate diagnostic logs for regenerated service definitions. Keep the
  existing controller read schedule, traffic retention and storage limits.

## [0.3.6] - 2026-12-20

### Before upgrading

Keep existing settings and schema v2 ledgers. Polling now requires at least
one second. The existing rotation policy still keeps today plus the previous
14 local days by default. No new cleanup or compaction is introduced.

### Added

- Default raw detail to a 4096 MiB used-page budget. Preserve custom budgets.
  Roll back oversized detail batches without losing hourly and daily totals.
- Below 4 GiB free on the ledger volume, keep rollups only. Below 1 GiB
  or when space is unknown, pause sampling and resume with a new baseline.
  The storage view and accounting API report skipped detail and reasons.
- Reject controller responses over 8 MiB or shorter than advertised.
  Use the same bounds for local sockets and HTTP. Keep passive defaults.

## [0.3.5] - 2026-12-19

### Before upgrading

**The sampler now automatically deletes expired connection detail.** It keeps
today and the previous 14 local calendar days by default. Back up older raw
records before starting the new sampler if you still need them. Set
`--raw-days N` (1–3650) on `run`, `install-service` or the bundled Skill's
`bootstrap.py install` to choose a different window. Bootstrap remembers the
setting on subsequent upgrades.

### Added

- Rotate up to 4,096 expired rows per successful sample after startup or a
  date change. Related path evidence expires with the rows. Daily and hourly
  totals, heartbeats and events remain available. No extra scheduler is needed.
- Show the last recorded window in the storage view and use it for the
  read-only preview. Automatic rotation reuses SQLite pages and does not run
  VACUUM. Use manual compaction if you need to shrink the file.
- Retry SQLite cleanup errors independently of sampling. Upgrading or opening a
  ledger alone does not prune rows. Rotation starts after a successful sample.

## [0.3.4] - 2026-12-19

### Added

- Add path and attribution queries. Keep configured dialers separate from observed chains and retain them only with raw samples.
- Add read-only storage previews and opt-in raw-detail budgets.

### Changed

- Default health and Agent health to passive local evidence. Require explicit opt-in for a live controller check and label the dashboard as passive.
- Reconcile core counters and process attribution and protect reused connection IDs and remote sources.
- Under policy v4, report unknown ownership as a coverage gap without generating app alerts for the placeholder. Re-run audits for v4 IDs.
- Move official website maintenance and deployment to the shared websites repository.

- Restore the original product page and its application usage example.

- Let the website fill the browser width and adapt its opening layout to the available height, including wide monitors and phone orientations.
- Collapse the daily CI matrix into two required Linux/macOS jobs while retaining policy, real launchd and distribution installation checks.

- Document the protected squash PR workflow, automatic remote task-branch deletion and existing local branch/worktree archive boundaries.

### Documentation

- Show the real dashboard with an isolated example ledger, improve mobile installation text, and add a share preview and a single portfolio footer.

- Add matching README and website Agent-install prompts and an end-to-end installation guide covering verified release sources, Skill setup, preserved settings/history and real background acceptance.

## [0.3.3] - 2026-10-25

### Fixed

- Enable disabled launchd jobs before bootstrapping them so install, upgrade and rollback can restart services on macOS. Existing database paths, service identities and history remain unchanged.

### Added

- Add opt-in tests against real macOS launchd for disabled-job recovery and Skill unload/reload, using only random test labels and temporary directories. Both macOS CI jobs run these checks.

## [0.3.2] - 2026-10-24

### Added

- Rename the product, Python distribution/module, CLI, Agent Skill and dashboard to Clash Verge Monitor.
- Keep the legacy CLI/module usable, reuse existing installation roots and service identities, and preserve the installed database path when upgrading.
- Prepare the renamed website domain and permanent redirects from the previous website. Published v0.3.1 assets retain their original names.

- Refresh the product website with the timmyagentic visual style while preserving installation, download and documentation paths.

## [0.3.1] - 2026-10-20

### Added

- CI across macOS/Linux and Python 3.11/3.14, distribution install checks, protected PR merges, immutable release tags and a verified tag-to-Release workflow.

- Add the public product website with release-aware setup, local-data boundaries and deployment configuration.

- Shared Agent query envelopes across CLI and HTTP, including runtime capabilities,
  query echo, dataset provenance, explicit zero/unknown data states and coverage warnings.
- Skill exploration, explicit source selection and actionable legacy-runtime errors.
- JSON argument/operation errors on stdout; HTTP API clients now read results under `data`.
- Light overview dashboard with local charts, process rankings, traffic destinations and history.

- Discover current-user Clash sockets and reconnect automatically in auto mode.
- Track successful idle polls, coverage, failures, reset events and core-counter gaps.
- Prevent concurrent samplers and reset baselines after outages, wake gaps and core resets.
- Add transactional schema v2 migrations, hourly route aggregates and safe backup/restore.
- Add filtered minute/connection/rule/chain exploration, CSV and local dashboard diagnostics.
- Policy v3 treats unknown/partial coverage as provisional and never infers full days from traffic dates.
- Configurable preview-first retention preserves daily and hourly summaries.

### Release and compatibility

- Publish the previously untagged `0.4.0rc1` work as `0.3.1`; no `0.4` stable release exists. Future stable releases advance one patch within the current release line.
- Preserve schema v2 and existing raw, daily, hourly and heartbeat history when updating an existing candidate installation. Upgrading from `0.3.0` adds schema v2 tables after a guarded backup; it does not delete history.
- Agent HTTP results are under `data`; CLI/HTTP query responses include coverage, provenance and explicit unknown/zero states. Consumers of the old HTTP shape must use the documented envelope.
- Close test SQLite connections explicitly to remove ResourceWarning noise.
- Report launchd status as unavailable when `launchctl` is absent, so portable reporting and non-loaded bootstrap inspection work on Linux.

## [0.3.0] - 2026-08-15

### Added

- TUN and UDP process attribution from a single batched local socket snapshot.
- Separate sampling and attribution readiness in health output.
- Source-address, per-connection, and periodic-cluster evidence for audit cases.
- Current-day cutoff and sample-freshness metadata in deterministic audit output.
- SQLite compaction reporting with `VACUUM` byte reclamation.
- Release metadata, artifact-content, clean-source, and version/tag gates.

### Changed

- Upgraded anomaly decisions to policy version 2.
- Treat chronic `unknown` traffic as an attribution coverage diagnostic instead
  of escalating it as a standalone security or traffic verdict.
- Reuse the last known process only for the lifetime of the same connection.
- Correct the polling cadence by subtracting work time from the requested
  sampling interval.
- Report untracked source files in installed-runtime provenance.

### Fixed

- Keep rollup freshness timestamps monotonic when deltas are written out of
  order, including after raw evidence is compacted.
- Treat malformed or literal `unknown` process metadata as an attribution gap
  instead of failing the whole controller snapshot.

### Safety

- All raw-retention commands remain a dry run until `--apply` is explicit, and
  reject cutoffs that are not exact `YYYY-MM-DD` dates before deleting rows.
- High volume, periodic traffic, and unknown attribution remain evidence to
  inspect; none is treated as proof of malicious behavior.

## [0.2.0] - 2026-07-19

- Added the Skill-first deterministic health, audit, evidence, maintenance, and
  stable-runtime bootstrap workflow.
- Added launchd sampler and read-only Web service installation.

## [0.1.0] - 2026-07-02

- Added the initial Mihomo connection sampler, SQLite ledger, process/host
  rollups, reports, and local CLI.
