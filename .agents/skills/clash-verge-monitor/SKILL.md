---
name: clash-verge-monitor
description: Audit and operate the local Clash Verge/Mihomo traffic ledger with deterministic evidence. Use when a user asks to install or start traffic monitoring, check sampler health, analyze recent or weekly abnormal traffic, identify high-traffic processes or hosts, investigate unknown process attribution, inspect an anomaly case, or safely plan data retention. Trigger for Chinese requests such as "分析最近一周异常流量", "谁用了最多代理流量", "unknown 为什么这么高", or "检查采样服务". This skill is macOS-first and does not use MCP or an embedded model.
---

# Clash Verge Monitor

Use the bundled scripts to retrieve passive evidence. The Agent chooses the comparison, interprets gaps, evaluates anomalies and explains uncertainty. Keep automatic sampling separate from analysis. Never change node selection, routing rules or controller settings.

## Resolve The Runtime

Resolve paths relative to this loaded skill directory. Do not assume the current working directory.

```bash
python3 scripts/bootstrap.py status --pretty
python3 scripts/monitor.py capabilities --pretty
python3 scripts/monitor.py health --pretty
```

Treat `bootstrap.py status` as installation truth and `monitor.py health` as runtime truth. A degraded sampler can still have an audit-ready historical database.

`capabilities` reports the selected runtime version, supported commands, limits and
coverage/data enums. The wrapper prefers the installed runtime even when invoked
from a newer checkout. A legacy runtime returns `runtime_upgrade_required` for
new commands; it never silently switches to source or installs an upgrade.
To explicitly inspect a candidate, pass `--runtime-source <repo>` and
`--database <ledger.sqlite>` to each command. This selects source without changing
installation or service state. Read `runtime_selection` and `runtime.version` in
the response before attributing results to a candidate. With no source override,
`--runtime-python` selects an interpreter, not a source checkout.

## Install Or Start Monitoring

1. Run `bootstrap.py install --dry-run --source <repo>`.
2. Report the runtime, database, plist, and whether an existing database will be adopted.
3. Run the install only when the user requested installation.
4. Add `--load` only when the user requested monitoring to start or restart.
5. Run `status` and `health` after installation.

```bash
python3 scripts/bootstrap.py install --source <repo> --database <existing-ledger.sqlite> --dry-run --pretty
python3 scripts/bootstrap.py install --source <repo> --database <existing-ledger.sqlite> --load --pretty
```

Bootstrap reuses existing legacy installation roots and service identities; if both roots exist, inspect them and select --app-root explicitly. Never move an existing database automatically. The stable runtime belongs under `~/Library/Application Support/clash-verge-monitor/`; LaunchAgents must not point into a mutable Skill cache or repository virtual environment.

## Investigate Traffic

1. Use passive `health` and report database readability and the latest saved heartbeat. Live controller reachability and live process attribution are unverified unless explicitly requested. Never add probes for a routine check, installation, dashboard visit or audit. Only when the user explicitly requests a live controller check, use `health --check-controller` with a supporting runtime. It reads the configured controller once. Never use a node delay endpoint or a third-party test URL.
2. Check `capabilities` for `history`. Read periods overlapping the requested window, then minute costs as needed. Use `accounting` for comparable bytes and coverage. Read `explore` with narrow filters and bounded pages.
3. Distinguish summary-only totals, missing observation, rejected input and unknown ownership. Report evidence and limits separately from the Agent’s explanation. No data is insufficient evidence for zero traffic.

```bash
python3 scripts/monitor.py history --section periods --start 2026-08-22T00:00Z --end 2026-08-23T00:00Z
python3 scripts/monitor.py history --section metrics --start 2026-08-22T01:00Z --end 2026-08-22T02:00Z
```

### Explicit legacy audit requests

Use the following policy commands only if the user explicitly requests the built-in audit or a legacy case. Verify their output against retained evidence.

```bash
python3 scripts/monitor.py audit --since 7 --baseline 30 --pretty
python3 scripts/monitor.py evidence --case-id <case_id> --pretty
```

Use these interpretations:

- `anomalies_detected`: describe the cases and inspect evidence before assigning a cause.
- `no_anomalies`: say no configured deterministic rule fired; do not claim all traffic is safe.
- `insufficient_data`: state the active window and baseline coverage explicitly.
- `unknown_process_ratio`: describe an attribution gap, not malicious traffic.

Read [anomaly-policy.md](references/anomaly-policy.md) when explaining thresholds or confidence. Read [output-contract.md](references/output-contract.md) before changing script integration.

## Maintenance And Uninstall

The sampler in this source version rotates raw detail after the first successful
sample on startup and each new local day. It keeps the previous 14 days plus
today by default. Check the selected runtime's support for `--raw-days` before
loading it. Review the cutoff and preserve any needed older evidence. Bootstrap
install accepts `--raw-days N` (1–3650) and inherits a previous choice. The
sampler preserves all daily and hourly history, heartbeats and events. Avoid
scheduling a second maintenance job. Manual retention TOML settings apply to
one command only.

Keep manual maintenance read-only until the user confirms a specific mutation. Show row counts and preserved rollups first. Prefer compaction when file-space recovery is required: it retains daily aggregates, deletes the selected raw evidence, and runs SQLite `VACUUM`.

```bash
python3 scripts/monitor.py maintain --before <YYYY-MM-DD> --mode compact --dry-run --pretty
python3 scripts/monitor.py maintain --before <YYYY-MM-DD> --mode compact --apply --pretty
```

Run uninstall without `--apply` first. It preserves data and logs even when applied.

```bash
python3 scripts/bootstrap.py uninstall --pretty
python3 scripts/bootstrap.py uninstall --apply --pretty
```

## Safety Rules

- Never modify Clash rules, close connections, block a process, or initiate extra deletion outside the configured sampler policy without approval.
- Never put a controller secret in shell history, plist arguments, logs, or JSON. Use `MIHOMO_SECRET` interactively or a mode-600 secret file for services.
- Never treat high traffic alone as malicious behavior.
- Never claim historical `unknown` traffic can be retroactively attributed.
- Never create a new empty database while answering an audit request; audit uses SQLite read-only mode.
- Stop and report the evidence after repeated lock, controller, or runtime failures. Consult [troubleshooting.md](references/troubleshooting.md) before retrying.

## Completion Evidence

For installation, return the stable runtime path, adopted database path, both service states, and health status. For audits, return the requested window, active baseline days, exact cases inspected, evidence limitations, and a concise conclusion. Do not expose the full raw JSON unless the user asks for it.

## Reliability (0.3.1 and later)

Use `--controller auto` for current-user socket discovery; an explicit endpoint stays pinned.
Health now uses successful sampling heartbeats, including idle polls. Legacy traffic timestamps
cannot establish coverage. Policy v4 lowers confidence for partial/unknown coverage; do not
reinterpret v2 or v3 case IDs as v4 cases. Re-run audit to obtain the current ID.

For filtered drill-down use the bundled wrapper:

```bash
python3 scripts/monitor.py explore --start 2026-08-22 --end 2026-08-22 --by process --route proxy --limit 50 --offset 0 --pretty
```

Group by process, host, route, hour, minute, connection, rule or chain. Filters
`--process`, `--host`, `--route` are exact matches. Sort by total/upload/download/time.
Advance offset by limit while `truncated` is true. Pages read live data and are not
an immutable snapshot. Consult `query`, `provenance`, `coverage`, `data_status`,
`retained_detail`, warnings and limitations together. `unobserved` and
`indeterminate_zero` never justify saying no traffic occurred; `observed_zero`
means zero retained sampled bytes with complete sampling coverage, not proof that
polling captured every short connection. `observed_nonzero` also requires checking
coverage before calling a total complete.
`backup`, `restore`, `retention`, and `migrate` provide maintenance workflows. Restore always
requires a new destination; restore, retention, migration and bootstrap rollback default to
preview. Use the explicit apply/load flags only within the user's authorized maintenance scope.
See the repository `docs/reliability.md` for the complete upgrade/rollback and measurement limits.

For runtime groupings advertised by capabilities, use `explore --by attribution --process unknown` to identify destination, transport and connection type. Use `explore --by path` to distinguish the reported chain from the optional configured relay sequence at sample time. Never infer ownership from a domain or an actual hop from today's profile. A null configured path means no recorded relay evidence.

## Reconcile and plan storage

If advertised, use `scripts/monitor.py accounting --start YYYY-MM-DD --end YYYY-MM-DD` first. The report covers all routes. Separate unknown owners from unobserved bytes, and report missing meter evidence explicitly. The optional `--breakdown` CLI scan can read the entire file. Do not run it for ordinary health checks. Inspect `maintain --mode compact --before YYYY-MM-DD --dry-run` before maintenance. Text payload estimates do not predict space recovered. Do not apply without explicit permission. An optional `bootstrap.py install --raw-budget-mib N` stops adding connection details once used pages reach the threshold. Daily and hourly rollups continue. An omitted budget inherits the setting; 0 on bootstrap explicitly clears it.
