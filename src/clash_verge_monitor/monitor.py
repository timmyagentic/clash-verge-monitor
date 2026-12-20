from __future__ import annotations

import sys
import logging
import math
import sqlite3
import time
from datetime import datetime, timedelta
from typing import Callable, Iterable

from .accounting import DEFAULT_RAW_DAYS, StoragePaused, validate_raw_days
from .client import MihomoClient
from .paths import Profile
from .models import ConnectionSnapshot, ProcessLookup, TrafficDelta
from .process_lookup import capture_process_lookup
from .store import LedgerStore
from .runtime_history import RuntimeHistory, micros


class DeltaComputer:
    def __init__(self) -> None:
        self._last: dict[str, tuple[int, int]] = {}
        self._identities: dict[str, tuple] = {}
        self._last_process: dict[str, str] = {}
        self._unknown_until: dict[str, float] = {}

    def fork(self) -> DeltaComputer:
        # Values are scalars or immutable tuples. Only the maps change during a sample.
        other = DeltaComputer()
        other._last = self._last.copy()
        other._identities = self._identities.copy()
        other._last_process = self._last_process.copy()
        other._unknown_until = self._unknown_until.copy()
        return other

    def compute(
        self,
        snapshots: Iterable[ConnectionSnapshot],
        now: datetime,
        since: datetime | None = None,
        paths: dict[str, tuple[str, str]] | None = None,
        resolve: Callable[[ConnectionSnapshot, float], str | None] | None = None,
    ) -> list[TrafficDelta]:
        deltas: list[TrafficDelta] = []
        seen: set[str] = set()

        for snapshot in snapshots:
            seen.add(snapshot.connection_id)
            identity = (snapshot.network, snapshot.source_ip, snapshot.source_port,
                        snapshot.destination_port, snapshot.started_at,
                        None if snapshot.started_at else (snapshot.destination_ip, snapshot.host))
            if self._identities.get(snapshot.connection_id) != identity:
                self._last.pop(snapshot.connection_id, None)
                self._last_process.pop(snapshot.connection_id, None)
                self._unknown_until.pop(snapshot.connection_id, None)
                self._identities[snapshot.connection_id] = identity
            previous = self._last.get(snapshot.connection_id)
            if previous and (snapshot.upload < previous[0] or snapshot.download < previous[1]):
                self._last_process.pop(snapshot.connection_id, None)
                self._unknown_until.pop(snapshot.connection_id, None)
            process = snapshot.process
            source = snapshot.owner_source if process != "unknown" else "unknown"
            if process == "unknown" and snapshot.connection_id in self._last_process:
                process, source = self._last_process[snapshot.connection_id], "cached"
            if process == "unknown" and resolve is not None:
                owner = resolve(snapshot, self._unknown_until.get(snapshot.connection_id, 0))
                if owner:
                    process, source = owner, "socket"
                elif owner == "":
                    self._unknown_until[snapshot.connection_id] = time.monotonic() + 30
            if process != "unknown":
                self._last_process[snapshot.connection_id] = process
                self._unknown_until.pop(snapshot.connection_id, None)
            self._last[snapshot.connection_id] = (snapshot.upload, snapshot.download)
            if previous is None:
                # Only count initial bytes if core metadata proves this connection
                # was created during an uninterrupted, successfully sampled interval.
                if since is None or snapshot.started_at is None or not since <= snapshot.started_at <= now:
                    continue
                previous = (0, 0)

            upload_delta = snapshot.upload - previous[0]
            download_delta = snapshot.download - previous[1]
            if upload_delta < 0 or download_delta < 0:
                continue
            if upload_delta == 0 and download_delta == 0:
                continue

            deltas.append(
                TrafficDelta(
                    ts=now,
                    date=now.date().isoformat(),
                    connection_id=snapshot.connection_id,
                    process=process,
                    owner_source=source,
                    host=snapshot.host,
                    destination_ip=snapshot.destination_ip,
                    source_ip=snapshot.source_ip,
                    source_port=snapshot.source_port,
                    destination_port=snapshot.destination_port,
                    network=snapshot.network,
                    connection_type=snapshot.connection_type,
                    chains=snapshot.chains,
                    path_context=paths.get(snapshot.chains[0]) if paths and snapshot.chains else None,
                    rule=snapshot.rule,
                    upload_bytes=upload_delta,
                    download_bytes=download_delta,
                )
            )

        for connection_id in list(self._last):
            if connection_id not in seen:
                del self._last[connection_id]
                del self._identities[connection_id]
                self._last_process.pop(connection_id, None)
                self._unknown_until.pop(connection_id, None)

        return deltas


def database_busy(exc: Exception) -> bool:
    return isinstance(exc, sqlite3.Error) and (getattr(exc, "sqlite_errorcode", 0) & 255) in (5, 6)


MIN_INTERVAL = 1.0


def validate_polling(interval: float, max_backoff: float) -> None:
    if not math.isfinite(interval) or interval < MIN_INTERVAL:
        raise ValueError("interval must be finite and at least 1 second")
    if not math.isfinite(max_backoff) or max_backoff < interval:
        raise ValueError("max_backoff must be finite and at least the polling interval")


class Sampler:
    def __init__(
        self,
        client: MihomoClient,
        store: LedgerStore,
        interval: float = 1.0,
        max_backoff: float = 30.0,
        process_lookup_factory: Callable[[], ProcessLookup] = capture_process_lookup,
        profile: Profile | None = None,
        raw_days: int = DEFAULT_RAW_DAYS,
        history: RuntimeHistory | None = None,
    ) -> None:
        validate_polling(interval, max_backoff)
        self.raw_days = validate_raw_days(raw_days)
        self._rotated_day = None
        self._retry_rotation_at = None
        self.profile = profile
        self.client = client
        self.store = store
        self.interval = interval
        self.max_backoff = max_backoff
        self.process_lookup_factory = process_lookup_factory
        self.delta_computer = DeltaComputer()
        self.last_success = None
        self.history = history or RuntimeHistory()
        self.next_capture = 0.0
        self.last_identity = None
        self.last_totals = None

    def _resolver(self) -> Callable[[ConnectionSnapshot, float], str | None] | None:
        """Share one table within a sample. Never carry port owners into the next sample."""
        if not self.client.config.local:
            return None
        lookup = None
        stats = self.history.current

        def resolve(item: ConnectionSnapshot, retry_at: float) -> str | None:
            nonlocal lookup
            if not item.source_port or item.network not in ("tcp", "udp", ""):
                return None
            if time.monotonic() < retry_at or (lookup is None and time.monotonic() < self.next_capture):
                stats["lookup_skipped"] = stats.get("lookup_skipped", 0) + 1
                return None
            if lookup is None:
                start = time.monotonic()
                self.next_capture = start + 5
                stats["lookup_runs"] = 1
                try:
                    lookup = self.process_lookup_factory()
                finally:
                    stats["lookup_us"] = micros(start)
            owner = lookup(item.source_ip, item.source_port, item.network or "tcp")
            return owner if owner and owner.lower() != "unknown" else ""
        return resolve

    def sample_once(self, now: datetime | None = None) -> int:
        self.history.begin(now or datetime.now().astimezone())
        try:
            return self._sample(now)
        except StoragePaused as exc:
            self.history.missed(self.history.now, "critical_disk" if exc.available is not None else "space_unknown", exc.available)
            raise
        except sqlite3.Error as exc:
            self.history.missed(self.history.now, "sqlite_busy" if database_busy(exc) else "write_failed")
            raise
        finally:
            self.history.finish()

    def _write(self, *args, **kwargs) -> None:
        start = time.monotonic()
        try:
            self.store.record_sample(*args, history=self.history, **kwargs)
        finally:
            self.history.current["write_us"] = micros(start)

    def _sample(self, now: datetime | None = None) -> int:
        timestamp = self.history.now
        started = time.monotonic()
        # Commit the baseline only after the database transaction succeeds.
        try:
            if isinstance(self.store, LedgerStore):
                self.history.current["min_free_bytes"] = self.store.check_sampling_space()
            stats = self.history.current
            read_start = time.monotonic()
            try:
                snapshots = self.client.connection_snapshots()
            finally:
                stats["controller_us"] = micros(read_start)
            stats["peak_connections"] = len(snapshots)
            if isinstance(self.client, MihomoClient) and hasattr(self.client, "last_response_bytes"):
                stats["response_bytes"] = self.client.last_response_bytes
            compute_start = time.monotonic()
            timestamp = now or datetime.now().astimezone()
            self.history.now = timestamp
            identity = getattr(self.client, 'identity', '')
            totals = getattr(self.client, 'last_totals', None)
            elapsed = (timestamp-self.last_success).total_seconds() if self.last_success else 0
            gap = elapsed < 0 or elapsed > max(5, self.interval * 3) or (self.last_success is not None and self.last_success.utcoffset() != timestamp.utcoffset())
            reset = totals is not None and self.last_totals is not None and any(
                a < b for a,b in zip(totals,self.last_totals))
            changed = self.last_identity is not None and self.last_identity != identity
            if gap or reset or changed:
                self.history.reset_reason = ("sampling_gap" if gap else
                                             "counter_reset" if reset else "controller_changed")
                computer = DeltaComputer()
            else:
                computer = self.delta_computer.fork()
            deltas = computer.compute(
                snapshots, timestamp,
                since=self.last_success if not (gap or reset or changed or self.history.pending) else None,
                resolve=self._resolver() if isinstance(self.client, MihomoClient) else None,
                paths=self.profile.snapshot() if self.profile else None,
            )
            stats["compute_us"] = max(0, micros(compute_start) - stats.get("lookup_us", 0))
            # A short busy transaction can be recovered from cumulative counters.
            # Do not claim time coverage or core reconciliation across the gap.
            covered = elapsed if self.last_success and not (gap or reset or changed or self.history.pending) else 0
            core_delta = tuple(a-b for a,b in zip(totals,self.last_totals)) if (
                covered > 0 and totals is not None and self.last_totals is not None) else None
            if hasattr(self.store, 'record_sample'):
                self._write(timestamp, deltas, interval=self.interval,
                    covered=covered, controller=getattr(self.client,'resolved_controller',''),
                    identity=identity, connection_count=len(snapshots), duration=time.monotonic()-started,
                    core_delta=core_delta, event='baseline_reset' if gap or reset or changed else None)
            else:
                self.store.record_deltas(deltas)
        except Exception as exc:
            if database_busy(exc):
                # Keep the committed baseline. The next frame still checks
                # duration, controller identity, counter rollback and ID reuse.
                raise
            self.delta_computer = DeltaComputer()
            self.last_success = None
            self.last_totals = None
            if isinstance(exc, (StoragePaused, sqlite3.Error)):
                raise  # Neither failures nor skipped intervals may advance the heartbeat.
            if hasattr(self.store, 'record_sample'):
                self._write(timestamp, [], interval=self.interval,
                    error=type(exc).__name__, controller=getattr(self.client,'resolved_controller',''),
                    identity=getattr(self.client,'identity',''), duration=time.monotonic()-started)
            raise
        self.delta_computer = computer
        self.last_success = timestamp
        self.last_identity = identity
        self.last_totals = totals
        rotation = time.monotonic()
        self._rotate_raw(timestamp)
        stats["rotation_us"] = micros(rotation)
        return len(deltas)

    def _rotate_raw(self, now: datetime) -> None:
        # Run under the sampler's existing writer lock, after the sample commits.
        if self._rotated_day == now.date() or not hasattr(self.store, "rotate_raw"):
            return
        if self._retry_rotation_at and now < self._retry_rotation_at:
            return
        try:
            if self.store.rotate_raw(now.date(), self.raw_days):
                self._rotated_day = now.date()
            self._retry_rotation_at = None
        except sqlite3.Error as exc:
            self._retry_rotation_at = now + timedelta(minutes=1)
            logging.getLogger(__name__).warning(
                "Raw retention failed (%s), retrying in one minute", type(exc).__name__
            )

    def run_forever(
        self,
        *,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        error_writer: Callable[[str], None] | None = None,
    ) -> None:
        write_error = error_writer or (lambda message: print(message, file=sys.stderr, flush=True))
        consecutive_failures = 0
        while True:
            started_at = monotonic()
            try:
                self.sample_once()
                consecutive_failures = 0
                delay = max(0.0, self.interval - (monotonic() - started_at))
            except StoragePaused:
                if consecutive_failures == 0:
                    write_error("Storage unavailable or critically low; sampling paused")
                consecutive_failures += 1
                delay = self.max_backoff
            except (KeyboardInterrupt, SystemExit):
                raise
            except Exception as exc:
                consecutive_failures += 1
                delay = min(self.max_backoff, self.interval * (2 ** min(consecutive_failures - 1, 8)))
                write_error(
                    "sampler error: {kind}: {message}; retrying in {delay:g}s".format(
                        kind=type(exc).__name__,
                        message="sampling failed",
                        delay=delay,
                    )
                )
            sleep(delay)
