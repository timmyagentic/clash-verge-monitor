# Clash Verge Monitor

Formerly Clash Verge Traffic Ledger. See [rename and upgrade compatibility](docs/renaming.md).

[项目官网](https://clash-verge-monitor.timmyagentic.si) · [网站源码与部署](website/README.md)

Local, Agent-native traffic auditor for Clash Verge Rev, with support for any Mihomo-compatible controller.

The runtime records future traffic from the Mihomo controller, attributes bytes to a process where possible, stores the data in SQLite, and exposes deterministic health, audit, evidence, reporting, and retention commands. The bundled Skill turns those commands into a natural-language workflow without MCP or a separate model API.

For the full Chinese project context and current MVP status, see [docs/project-brief.zh-CN.md](docs/project-brief.zh-CN.md).

## Install with an AI agent

Paste this into your local coding Agent:

> Install the latest official stable Clash Verge Monitor on this Mac and start
> background monitoring. Follow
> <https://raw.githubusercontent.com/timmyagentic/clash-verge-monitor/main/INSTALL.md>,
> preserve settings and historical summaries, review raw retention before startup,
> install the Skill for this Agent, and verify live sampling and the local dashboard.

The [installation guide](INSTALL.md) covers Python/controller prerequisites,
verified downloads, existing installations, Skill setup and background acceptance.

## Current release

**v0.3.7 records passive sampling history and limits process lookups.** Allow at least one second between
samples. A controller response over 8 MiB is a failed sample. No partial
snapshot becomes a new baseline.

The default detail budget is 4 GiB of used database pages. Set
`--raw-budget-mib N` to override it. When the budget is reached or the ledger
volume has less than 4 GiB free, new traffic contributes to rollups only.
Below 1 GiB free, or when available space cannot be read, the sampler pauses
and rechecks space locally. It starts a fresh baseline after recovery.
Rollups and SQLite overhead can grow beyond the detail budget.
See **采集与存储** for omitted detail and the current storage state.

**Raw connection detail rotates automatically.** Before starting the
sampler, back up any older detail you need. It keeps today and the previous 14
local calendar days by default. [Choose a different window](#raw-history)
with `--raw-days`. Daily and hourly totals remain available indefinitely.

## Accounting and path evidence

Use the **采集与存储** view or `accounting --start YYYY-MM-DD --end YYYY-MM-DD`
to reconcile byte counters, process evidence and disk use. See the
[reliability guide](docs/reliability.md) for retention, backups and the default
raw-detail budget.

In a source checkout, pass `run --profile /absolute/path/to/profile.json` to capture optional local dialer context. YAML profiles require PyYAML in the sampler interpreter. Choose the active file corresponding to the monitored controller. Only explicit static proxy names and dialer relationships are used. The profile cannot establish which hops an existing socket actually used. The default sampler remains independent of profile files.

Use `explore --start YYYY-MM-DD --end YYYY-MM-DD --by path` for observed and configured paths, or `--by attribution --process unknown` for unattributed destinations grouped by transport. Both groupings require raw detail. Old ledgers remain readable with null configured paths. Re-run audit after moving to policy v4.

## Passive operation

The sampler reads existing Mihomo connections via `/connections`. It never runs node delay tests, fetches third-party sites, or changes selections. Dashboard requests, reports and default `health` read local evidence only. A fresh heartbeat confirms a recent sample, not current controller reachability. `doctor` and `health --check-controller` are manual diagnostics only. These issue one controller version read and one connection snapshot, without external speed tests. The legacy `--no-controller-check` flag remains supported.

## Agent queries

The primary machine interface is the bundled
[Clash Verge Monitor Skill](.agents/skills/clash-verge-monitor/SKILL.md).
Start with `capabilities`, then passive `health`. The Agent interprets coverage,
bytes and process attribution from `accounting` and `explore`. Legacy `audit`
and `evidence` remain available on explicit request.

Since v0.3.7, `history` reads saved sampling periods or runtime minutes.
It accepts a half-open interval with UTC offsets. Rows describe whole
intersecting periods or minutes. Check coverage before interpreting missing
detail. Queries never contact a controller or start a sampling job.

```bash
python3 .agents/skills/clash-verge-monitor/scripts/monitor.py capabilities
python3 .agents/skills/clash-verge-monitor/scripts/monitor.py explore --runtime-source . --database /path/to/ledger.sqlite --start 2026-08-22 --end 2026-08-22 --route proxy --limit 50
python3 .agents/skills/clash-verge-monitor/scripts/monitor.py history --runtime-source . --database /path/to/ledger.sqlite --start 2026-08-22T00:00Z --end 2026-08-23T00:00Z --section periods
```

Installed runtime selection is explicit in the result. New source does not imply
an upgraded installation; `--runtime-source` opts into a checkout without changing
the sampler. See the [machine contract](.agents/skills/clash-verge-monitor/references/output-contract.md)
for empty/missing data states, error codes, HTTP compatibility, and live-read limits.

## Raw history

By default the sampler keeps **today and the previous 14 local calendar days**.
For example, on December 19 it keeps December 5 onward. Daily and hourly
aggregates stay available indefinitely. Set `--raw-days 30` on `run`,
`install-service` or the bundled Skill's `bootstrap.py install` to keep a longer
window. The supported range is 1–3650. Bootstrap remembers the choice on upgrade.

The first successful sample after startup or a date change starts a sweep.
Each sample removes at most 4,096 expired rows until caught up, including
associated path evidence. SQLite reuses the resulting free pages. There is no
additional service, scheduled task or automatic VACUUM. Back up any older raw
history you need before starting the new sampler. The storage view shows the
last recorded policy and offers a read-only estimate.

## Release status

The stable release is [`v0.3.7`](https://github.com/timmyagentic/clash-verge-monitor/releases/tag/v0.3.7).
GitHub Release provides the wheel, source archive and SHA-256 checksums.
Upgrades reuse the existing database path and service identity.
[CI](https://github.com/timmyagentic/clash-verge-monitor/actions/workflows/ci.yml)
checks Linux, macOS, repository policy, builds and fresh wheel installation. Main requires an up-to-date PR, both Linux/macOS checks and
resolved discussions, with no bypass actors. See [CONTRIBUTING.md](CONTRIBUTING.md)
and [the release process](docs/releasing.md).

Publication, source and installation are checked separately. Use bootstrap status
and health to inspect this Mac. Upgrading an existing schema v2 candidate adopts
the same database. Once sampling resumes, the configured raw history window applies.

## Why this project exists

Clash Verge/Mihomo logs are useful for connection history, but they usually do not preserve exact historical per-connection byte deltas. `clash-verge-monitor` records those deltas while the core is running, so daily app-level usage can be reconstructed later.

## References

This repo intentionally keeps the first version small and local. It borrows proven ideas from:

- [MetaCubeX/metacubexd](https://github.com/MetaCubeX/metacubexd): official Mihomo dashboard patterns for `/connections`, `/traffic`, and controller interactions.
- [haishanh/yacd](https://github.com/haishanh/yacd): high-star Clash dashboard UI and connection-list behavior.
- [foru17/neko-master](https://github.com/foru17/neko-master): heavier analytics approach with buffered connection ingestion.
- [zhf883680/clash-traffic-monitor](https://github.com/zhf883680/clash-traffic-monitor): SQLite/minute-bucket traffic monitor model.
- [Mooouy/clash-traffic-monitor](https://github.com/Mooouy/clash-traffic-monitor): small Python per-process monitor using `/connections`.
- [xth1227/Clash-Traffic-Bar](https://github.com/xth1227/Clash-Traffic-Bar): macOS menu bar patterns for Clash Verge unix-socket access and `lsof` fallback attribution.

## MVP

- Discover the current-user service socket automatically; explicit endpoints remain pinned.
- Optionally connect to an HTTP controller for non-Verge Mihomo setups.
- Poll `/connections` at a configurable interval.
- Compute byte deltas per Mihomo connection id.
- Baseline pre-existing connections; count initial bytes only when a start timestamp proves a connection began within a continuously sampled interval.
- Attribute process from Mihomo metadata first, then capture at most one TCP/UDP `lsof` socket table after each controller snapshot that still needs localhost or TUN fallback attribution.
- Store raw deltas and daily rollups in SQLite.
- Provide CLI commands for `doctor`, `run`, `today`, and `export`.
- Install or remove a per-user `launchd` sampler service.
- Print database, sampler, and attribution health; expose deterministic anomaly and evidence output; provide a read-only local Web dashboard; and prune or compact old raw deltas.

## Agent-first Skill

The canonical Skill is
`.agents/skills/clash-verge-monitor/`. From Codex, invoke it with requests
such as "analyze the last week of Clash Verge traffic", "why is unknown traffic
high?", or "install and start monitoring".

The bundled bootstrap installs a versioned runtime under
`~/Library/Application Support/clash-verge-monitor/`. It adopts an
existing database by path and never moves it automatically.

```bash
python3 .agents/skills/clash-verge-monitor/scripts/bootstrap.py status --pretty
python3 .agents/skills/clash-verge-monitor/scripts/bootstrap.py install --source "$PWD" --dry-run --pretty
python3 .agents/skills/clash-verge-monitor/scripts/bootstrap.py install --source "$PWD" --load --pretty
python3 .agents/skills/clash-verge-monitor/scripts/monitor.py audit --since 7 --baseline 30 --pretty
```

Installation is idempotent. `--load` is explicit because it replaces and
restarts the per-user sampler and dashboard LaunchAgents. Uninstall and data
maintenance also default to a dry run.

The repository release and the locally installed runtime are separate states.
Use `bootstrap.py status` to inspect the installed version and provenance; only
deploy from a verified official release source archive or a clean checkout of
the same release tag.

## Developer quick start

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
python -m clash_verge_monitor health --no-controller-check
python -m clash_verge_monitor run --interval 1
python -m clash_verge_monitor today
```

By default the database is created at `data/ledger.sqlite` under the current working directory.

## Commands

```bash
python -m clash_verge_monitor health --no-controller-check
python -m clash_verge_monitor run --interval 1 --database data/ledger.sqlite
python -m clash_verge_monitor today --database data/ledger.sqlite
python -m clash_verge_monitor export --date 2026-07-02 --format markdown --output report.md
python -m clash_verge_monitor export --date 2026-07-02 --format csv --output report.csv
python -m clash_verge_monitor status --database data/ledger.sqlite
python -m clash_verge_monitor anomalies --database data/ledger.sqlite
python -m clash_verge_monitor health --database data/ledger.sqlite --pretty
python -m clash_verge_monitor audit --database data/ledger.sqlite --since 7 --baseline 30 --pretty
python -m clash_verge_monitor evidence --database data/ledger.sqlite --case-id CASE_ID --pretty
python -m clash_verge_monitor maintenance --database data/ledger.sqlite --before 2026-07-01 --dry-run --pretty
python -m clash_verge_monitor web --database data/ledger.sqlite --port 8765
python -m clash_verge_monitor prune --database data/ledger.sqlite --before 2026-07-01 --dry-run
python -m clash_verge_monitor compact --database data/ledger.sqlite --before 2026-07-01 --dry-run
```

Manual maintenance commands default to a preview. They mutate the ledger only
when the same reviewed cutoff is rerun with `--apply`.

For HTTP controller mode:

```bash
python -m clash_verge_monitor doctor --controller http://127.0.0.1:9090 --secret "$MIHOMO_SECRET"
```

To install a login-time sampler on macOS:

```bash
python -m clash_verge_monitor install-service --database data/ledger.sqlite --interval 1
python -m clash_verge_monitor uninstall-service
```

Use `--no-load` to write the LaunchAgent plist without starting it immediately.
`status` checks the default service label with read-only `launchctl print`; pass
`--no-service-check` to report database-only status.

For persistent HTTP-controller authentication, use a mode-600 `--secret-file`.
Plain `--secret` values are intentionally rejected by `install-service` so they
cannot be written into plist arguments.

## Limits

- This records future traffic only. It cannot recover exact bytes from old Clash Verge logs that lack byte counters.
- Process attribution depends on Mihomo metadata and visible local TCP/UDP sockets. Ambiguous endpoints or sockets that disappear before sampling may remain `unknown`; health and audit output report that coverage gap explicitly.
- Current-day audit windows are partial and report their exact latest sample. An `unknown_process_ratio` is a coverage diagnostic, not proof of unwanted traffic.
- Applied compaction deletes raw drill-down history before the chosen cutoff, preserves daily rollups, and runs SQLite `VACUUM` to reclaim file space.
- The Web UI is intentionally read-only and local. It shows summary cards, a 7-day trend, anomaly hints, process totals, and host totals. The authoritative data remains in SQLite.
- Anomaly cases are deterministic evidence, not malware verdicts. High volume and `unknown` attribution require contextual review.

## Dashboard

The local dashboard now opens with a traffic overview, upload/download trend,
application ranking and destinations. Select a date or proxy/direct scope; open
an application or destination to inspect retained minute/connection details.
The History tab shows the preceding seven days. Sampling details are collapsed
by default, and dates without coverage display unknown rather than fabricated zero usage.

Chart.js 4.4.8 and Tabler Icons 3.31.0 are bundled locally under package assets
with their licenses. There are no runtime CDN requests. The visual QA record is
[design-qa.md](design-qa.md). Opening a source preview does not upgrade the installed service.
