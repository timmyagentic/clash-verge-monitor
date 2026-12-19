from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .client import ControllerConfig, MihomoClient, needs_process_lookup
from .contracts import action_item, warning_item
from .models import ConnectionSnapshot, ProcessLookup
from .process_lookup import capture_process_lookup
from .service import DEFAULT_LABEL, service_state
from .store import LedgerStore


ControllerProbe = Callable[[ControllerConfig], dict[str, Any]]
ServiceStateReader = Callable[[str], str]
MIN_KNOWN_ATTRIBUTION_RATIO = 0.75


def summarize_attribution(
    connections: list[dict[str, Any]],
    *,
    process_lookup: ProcessLookup | None = None,
) -> dict[str, Any]:
    snapshots = [
        ConnectionSnapshot.from_api_item(item, process_lookup=process_lookup)
        for item in connections
        if isinstance(item, dict)
    ]
    total = len(snapshots)
    known = sum(snapshot.process != "unknown" for snapshot in snapshots)
    unknown = total - known
    known_ratio = known / total if total else 1.0
    source_counts: dict[str, int] = {}
    for snapshot in snapshots:
        source = snapshot.source_ip or "unknown"
        source_counts[source] = source_counts.get(source, 0) + 1
    return {
        "known_connections": known,
        "unknown_connections": unknown,
        "known_ratio": round(known_ratio, 6),
        "status": "healthy" if not total or known_ratio >= MIN_KNOWN_ATTRIBUTION_RATIO else "degraded",
        "minimum_known_ratio": MIN_KNOWN_ATTRIBUTION_RATIO,
        "sources": [
            {"source_ip": source, "connection_count": count}
            for source, count in sorted(source_counts.items(), key=lambda item: (-item[1], item[0]))
        ],
    }


def probe_controller(config: ControllerConfig) -> dict[str, Any]:
    client = MihomoClient(config)
    version = client.version()
    connections = [
        item for item in (client.raw_connections().get("connections") or []) if isinstance(item, dict)
    ]
    process_lookup = (
        capture_process_lookup(timeout=min(config.timeout, 2.0))
        if config.local and needs_process_lookup(connections)
        else None
    )
    return {
        "reachable": True,
        "resolved_target": client.resolved_controller,
        "version": version,
        "connection_count": len(connections),
        "attribution": summarize_attribution(connections, process_lookup=process_lookup),
    }


def _sample_age(latest_sample: str | None, now: datetime) -> float | None:
    if not latest_sample:
        return None
    sampled_at = datetime.fromisoformat(latest_sample)
    if sampled_at.tzinfo is None:
        sampled_at = sampled_at.replace(tzinfo=timezone.utc)
    return (now.astimezone(timezone.utc) - sampled_at.astimezone(timezone.utc)).total_seconds()


def inspect_health(
    database: str | Path,
    controller: ControllerConfig,
    *,
    service_label: str | None = DEFAULT_LABEL,
    max_sample_age_seconds: float = 180.0,
    now: datetime | None = None,
    controller_probe: ControllerProbe = probe_controller,
    service_state_reader: ServiceStateReader = service_state,
    check_controller: bool = False,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    timestamp = now or datetime.now(timezone.utc)
    path = Path(database).expanduser().resolve()
    warnings: list[dict[str, Any]] = []
    next_actions: list[dict[str, Any]] = []

    database_data: dict[str, Any] = {
        "path": str(path),
        "exists": path.is_file(),
        "readable": False,
        "latest_sample": None,
        "sample_age_seconds": None,
        "fresh": False,
        "rollup_bounds": {"first_date": None, "last_date": None},
    }
    paused = False
    if path.is_file():
        try:
            store = LedgerStore(path, read_only=True)
            latest_sample = store.latest_delta_timestamp()
            state = store.sampling_state()
            heartbeat = state.get('last_success')
            age = _sample_age(heartbeat, timestamp)
            database_data['heartbeat'] = state
            database_data['coverage'] = store.coverage(timestamp.astimezone().date().isoformat(), timestamp.astimezone().date().isoformat(), now=timestamp.astimezone())
            day = timestamp.astimezone().date().isoformat()
            database_data['accounting'] = store.accounting(day, day)
            disk = database_data["accounting"]["storage"]
            paused = disk["write_mode"] == "paused"
            if paused:
                warnings.append(warning_item("storage_paused", "Sampling paused for disk protection.",
                                             reason=disk["pressure_reason"]))
            elif disk["pressure_reason"] == "low_disk":
                warnings.append(warning_item("low_disk", "Low disk space. Retaining only rollups."))
            elif disk["detail_over_budget"]:
                warnings.append(warning_item("raw_budget_reached", "Raw detail paused at the configured budget. Rollups continue."))
            if database_data["accounting"]["summary_only_bytes"]:
                warnings.append(warning_item("summary_only", "Some traffic today has rollups but no raw detail."))
            database_data['last_traffic_age_seconds'] = _sample_age(latest_sample, timestamp)
            database_data.update(
                {
                    "readable": True,
                    "latest_sample": latest_sample,
                    "sample_age_seconds": round(age, 3) if age is not None else None,
                    "fresh": age is not None and 0 <= age <= max_sample_age_seconds and state.get("status") == "ok",
                    "rollup_bounds": store.rollup_bounds(),
                }
            )
        except Exception as exc:
            database_data["error"] = f"{type(exc).__name__}: {exc}"
            warnings.append(warning_item("database_unreadable", "The ledger database could not be read."))
            next_actions.append(action_item("inspect_database", "Check the ledger path and SQLite integrity."))
    else:
        warnings.append(warning_item("database_missing", "No ledger database exists at the configured path."))
        next_actions.append(action_item("install_sampler", "Install or start the traffic sampler."))

    sampler_data: dict[str, Any] = {"checked": service_label is not None, "label": service_label, "state": None}
    if service_label:
        state = service_state_reader(service_label)
        sampler_data["state"] = state
        if state != "running":
            warnings.append(
                warning_item("sampler_not_running", "The launchd sampler is not running.", state=state)
            )
            next_actions.append(action_item("inspect_sampler", "Inspect the sampler service and error log."))

    controller_data: dict[str, Any] = {
        "checked": check_controller,
        "target": controller.controller if check_controller else None,
        "reachable": None,
    }
    if check_controller:
        try:
            controller_data.update(controller_probe(controller))
        except Exception as exc:
            controller_data.update(
                {
                    "reachable": False,
                    "error": type(exc).__name__,
                }
            )
            warnings.append(
                warning_item("controller_unreachable", "The Clash Verge/Mihomo controller is unreachable.")
            )
            next_actions.append(action_item("start_clash_verge", "Check controller discovery or the explicitly configured endpoint; a running process is not proof of reachability."))

    attribution = controller_data.get("attribution")
    attribution_ready = None if not isinstance(attribution, dict) else True
    if isinstance(attribution, dict) and attribution.get("status") == "degraded":
        attribution_ready = False
        warnings.append(
            warning_item(
                "process_attribution_degraded",
                "Live traffic is being sampled, but too few connections can be attributed to a process.",
                known_ratio=attribution.get("known_ratio"),
                minimum_known_ratio=attribution.get("minimum_known_ratio", MIN_KNOWN_ATTRIBUTION_RATIO),
            )
        )
        next_actions.append(
            action_item(
                "inspect_process_attribution",
                "Inspect TUN source endpoints, lsof availability, and unknown-process evidence.",
            )
        )

    if database_data["readable"] and not database_data["fresh"]:
        warnings.append(
            warning_item(
                "sample_stale",
                "The ledger is readable but its latest sample is stale.",
                max_sample_age_seconds=max_sample_age_seconds,
            )
        )

    audit_ready = bool(database_data["readable"] and database_data["rollup_bounds"]["last_date"])
    service_ready = not service_label or sampler_data["state"] == "running"
    controller_ready = not check_controller or controller_data["reachable"] is True
    sampling_ready = bool(not paused and database_data["fresh"] and service_ready and controller_ready)
    if sampling_ready and attribution_ready is not False:
        status = "healthy"
    elif audit_ready:
        status = "degraded"
    else:
        status = "unavailable"

    return (
        {
            "status": status,
            "audit_ready": audit_ready,
            "sampling_ready": sampling_ready,
            "mode": "manual_controller_check" if check_controller else "passive",
            "attribution_ready": attribution_ready,
            "database": database_data,
            "sampler": sampler_data,
            "controller": controller_data,
        },
        warnings,
        next_actions,
    )
