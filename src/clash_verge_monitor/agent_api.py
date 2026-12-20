"""Shared read-only machine interface for CLI and HTTP consumers."""

from contextlib import closing
from datetime import datetime
import hashlib
from typing import Any

from .accounting import CRITICAL_RESERVE, DEFAULT_RAW_BUDGET, DETAIL_RESERVE
from .client import MAX_RESPONSE_BYTES
from .monitor import MIN_INTERVAL
from .audit import POLICY_VERSION, audit_traffic, build_evidence, find_case
from .contracts import envelope, warning_item
from .explore import explore
from .store import LedgerStore
from .runtime_history import history
from .telemetry import SCHEMA_VERSION as DATABASE_SCHEMA_VERSION


READ_COMMANDS = ["capabilities", "health", "audit", "evidence", "explore", "accounting", "history"]


def capabilities() -> dict[str, Any]:
    return envelope(
        "capabilities",
        {
            "observation": {"default": "passive", "sampler_reads": ["/connections"],
                            "manual_controller_check": "health --check-controller"},
            "commands": READ_COMMANDS + ["maintenance", "backup", "restore", "retention", "migrate"],
            "read_only_commands": READ_COMMANDS,
            "database_schema_version": DATABASE_SCHEMA_VERSION,
            "policy_version": POLICY_VERSION,
            "groupings": ["process", "host", "route", "hour", "minute", "connection", "rule", "chain", "path", "attribution"],
            "sorts": ["total", "upload", "download", "time"],
            "limits": {"explore_max_rows": 1000, "max_range_days": 367,
                       "min_interval_seconds": MIN_INTERVAL, "max_controller_response_bytes": MAX_RESPONSE_BYTES,
                       "default_raw_budget_bytes": DEFAULT_RAW_BUDGET,
                       "detail_reserve_bytes": DETAIL_RESERVE, "critical_reserve_bytes": CRITICAL_RESERVE},
            "coverage_states": ["complete", "partial", "unknown"],
            "data_states": ["unobserved", "indeterminate_zero", "observed_zero", "observed_nonzero"],
            "http_endpoints": ["/api/capabilities", "/api/accounting", "/api/history", "/api/explore", "/api/audit", "/api/evidence"],
            "pagination": "limit/offset; new requests read live data, not a stable pagination snapshot",
            "date_semantics": "Inclusive dates in the recorded local calendar; timestamps retain UTC offsets.",
        },
    )


def provenance(store: LedgerStore) -> dict[str, Any]:
    """Identify the selected dataset without falsely promising immutable snapshots."""
    with closing(store.connect()) as conn:
        schema = conn.execute("PRAGMA user_version").fetchone()[0]
    state = store.sampling_state()
    path = str(store.path.resolve())
    return {
        "dataset_id": "path-sha256:" + hashlib.sha256(path.encode()).hexdigest(),
        "dataset_identity": "Resolved path identity; copies and replacements are not content-addressed.",
        "database_schema_version": schema,
        "latest_sample": store.latest_delta_timestamp(),
        "last_success": state.get("last_success"),
        "available_rollups": store.rollup_bounds(),
        "read_completed_at": datetime.now().astimezone().isoformat(),
        "consistency": "live_non_atomic",
        "timezone": "Recorded local calendar dates; per-sample timestamps carry offsets.",
    }


def query_response(operation: str, store: LedgerStore, **query: Any) -> dict[str, Any]:
    started_at = datetime.now().astimezone().isoformat()
    warnings, actions = [], []
    if operation == "explore":
        query = {
            "by": "process", "process": "", "host": "", "route": "",
            "limit": 50, "offset": 0, "sort": "total", **query,
        }
        data = explore(store, **query)
        if data["coverage"]["status"] != "complete":
            warnings.append(warning_item(
                "sampling_coverage_incomplete",
                "Coverage is partial or unknown. Zero observed bytes do not establish zero traffic.",
            ))
        if data["retained_detail"]["status"] == "partial":
            warnings.append(warning_item(
                "retained_detail_incomplete",
                "Some detail has been removed; totals describe retained detail only.",
            ))
    elif operation == "history":
        data = history(store, **query)
        if not data["history_available"]:
            warnings.append(warning_item("history_unavailable", "No sampling history recorded in this database."))
    elif operation == "accounting":
        data = store.accounting(query["start"], query["end"])
        if query.get("breakdown"):
            from .accounting import breakdown
            data["storage"]["breakdown"] = breakdown(store)
        data["coverage"] = store.coverage(query["start"], query["end"])
        if data["coverage"]["status"] != "complete":
            warnings.append(warning_item("sampling_coverage_incomplete", "Missing intervals are not zero traffic."))
        if data["meter"]["difference_bytes"] is None:
            warnings.append(warning_item("comparison_unknown", "No comparable controller samples."))
        if data["summary_only_bytes"]:
            warnings.append(warning_item("summary_only", "Some traffic was recorded in rollups only."))
    elif operation == "audit":
        query = {"window_days": 7, "baseline_days": 30, "case_limit": 50, **query}
        data, warnings, actions = audit_traffic(store, **query)
    elif operation == "evidence":
        query = {"limit": 20, **query}
        case = find_case(store, query["case_id"])
        data = build_evidence(store, case, limit=query["limit"])
        warnings.append(warning_item(
            "live_case_recomputed",
            "Case IDs identify policy and query, not an immutable snapshot. Evidence uses current retained data.",
        ))
    else:
        raise ValueError("Unknown read operation")
    result = envelope(operation, data, warnings=warnings, next_actions=actions)
    result["query"] = query
    result["provenance"] = {**provenance(store), "read_started_at": started_at}
    return result
