"""Bounded observations produced only by the existing sampler callbacks."""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
import json
import resource
import sqlite3
import sys
import time
import uuid

from .accounting import StorageDecision


def micros(start: float) -> int:
    return round((time.monotonic() - start) * 1_000_000)


@dataclass
class StorageGap:
    first: str
    last: str
    reason: str
    count: int = 0
    minimum: int | None = None


class RuntimeHistory:
    """Commit state with each sample, flush full-cycle costs one sample later."""

    def __init__(self) -> None:
        self.run = uuid.uuid4().hex
        self.pending: list[StorageGap] = []
        self.minutes = {}
        self.current = {}
        self.last_prune = None

    def begin(self, now: datetime) -> None:
        self.now = now
        self.started = time.monotonic()
        self.cpu = time.process_time()
        self.current = {"cycles": 1}
        self.reset_reason = None

    def finish(self) -> None:
        self.current['cycle_us'] = micros(self.started)
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        self.current["peak_rss_bytes"] = rss if sys.platform == "darwin" else rss * 1024
        self.current['cpu_us'] = round((time.process_time() - self.cpu) * 1_000_000)
        self.current.update({f"peak_{k}": v for k, v in self.current.items() if k.endswith("_us")})
        minute = int(self.now.timestamp()) // 60 * 60
        # A full disk must not turn into an unbounded in-memory queue.
        if len(self.minutes) >= 60 and minute not in self.minutes:
            oldest = self.minutes.pop(min(self.minutes))
            self.current["discarded_cycles"] = oldest["cycles"] + oldest.get("discarded_cycles", 0)
        totals = self.minutes.setdefault(minute, {})
        merge_metrics(totals, self.current)

    def missed(self, now: datetime, reason: str, free: int | None = None) -> None:
        if not self.pending or self.pending[-1].reason != reason:
            if len(self.pending) < 60:
                self.pending.append(StorageGap(now.isoformat(), now.isoformat(), reason))
            else:
                self.pending[-1].reason = "mixed_storage_gap"
        gap = self.pending[-1]
        gap.last = now.isoformat()
        if free is not None:
            gap.minimum = min(free, gap.minimum) if gap.minimum is not None else free
            self.current["min_free_bytes"] = free
        gap.count += 1
        self.current["failed_writes"] = 1

    def committed(self) -> None:
        self.pending.clear()
        self.minutes.clear()
        self.last_prune = self.now.date()

    def write(self, db: sqlite3.Connection, budget: int, now: datetime, decision: StorageDecision,
              error: str | None, rows: list) -> None:
        if self.last_prune != now.date():
            # Avoid executescript: it would commit the outer sampling transaction.
            db.execute("""CREATE TABLE IF NOT EXISTS sampling_periods(
                id INTEGER PRIMARY KEY,run TEXT,state TEXT,reason TEXT,start_at TEXT,
                last_at TEXT,end_at TEXT,samples INTEGER,omitted_rows INTEGER,
                omitted_bytes INTEGER,min_free_bytes INTEGER,max_used_bytes INTEGER,budget_bytes INTEGER)""")
            db.execute("""CREATE TABLE IF NOT EXISTS runtime_minutes(
                minute INTEGER,run TEXT,metrics TEXT,PRIMARY KEY(minute,run))""")
            db.execute("DELETE FROM runtime_minutes WHERE minute<?", (int(now.timestamp()) - 30 * 86400,))
            db.execute("DELETE FROM sampling_periods WHERE julianday(last_at)<julianday(?)-90", (now.isoformat(),))
        for minute, stats in self.minutes.items():
            row = db.execute("SELECT metrics FROM runtime_minutes WHERE minute=? AND run=?",
                             (minute, self.run)).fetchone()
            totals = json.loads(row[0]) if row else {}
            merge_metrics(totals, stats)
            db.execute("INSERT OR REPLACE INTO runtime_minutes VALUES(?,?,?)",
                       (minute, self.run, json.dumps(totals, separators=(',', ':'))))
        ts = now.isoformat()
        reason, free, used = decision
        free = min(free, self.current.get("min_free_bytes", free))
        self.current["min_free_bytes"] = free
        self.current["peak_used_bytes"] = used
        previous = db.execute("SELECT * FROM sampling_periods ORDER BY id DESC LIMIT 1").fetchone()
        same_run = previous and previous['run'] == self.run
        if self.pending:
            if same_run:
                db.execute("UPDATE sampling_periods SET end_at=? WHERE id=?",
                           (self.pending[0].first, previous["id"]))
            # Disk measurements taken after recovery cannot describe an outage.
            for i, gap in enumerate(self.pending):
                until = self.pending[i + 1].first if i + 1 < len(self.pending) else ts
                state = "paused" if gap.reason in ("critical_disk", "space_unknown") else "storage_blocked"
                db.execute("""INSERT INTO sampling_periods VALUES(NULL,?,?,?,?,?,?,?,0,0,?,NULL,?)""",
                           (self.run, state, gap.reason, gap.first, gap.last, until, gap.count,
                            gap.minimum, budget))
            same_run = False
        elif same_run and self.reset_reason:
            # No state is known between the last comparable frame and this one.
            boundary = previous["last_at"]
            if now > datetime.fromisoformat(boundary):
                db.execute("UPDATE sampling_periods SET end_at=? WHERE id=?", (boundary, previous["id"]))
                db.execute("""INSERT INTO sampling_periods VALUES(NULL,?,?,?,?,?,?,0,0,0,NULL,NULL,?)""",
                           (self.run, "gap", self.reset_reason, boundary, boundary, ts, budget))
            same_run = False
        if error:
            state = 'response_rejected' if error == 'ControllerResponseError' else 'sample_failed'
            reason = error
        else:
            state = 'summary_only' if reason else 'full'
        omitted = rows if state == 'summary_only' else []
        amount = sum(row.upload_bytes + row.download_bytes for row in omitted)
        if same_run and previous['state'] == state and previous['reason'] == reason:
            db.execute("""UPDATE sampling_periods SET last_at=?,samples=samples+1,
                omitted_rows=omitted_rows+?,omitted_bytes=omitted_bytes+?,
                min_free_bytes=coalesce(min(min_free_bytes,?),min_free_bytes,?),
                max_used_bytes=max(max_used_bytes,?) WHERE id=?""",
                (ts, len(omitted), amount, free, free, used, previous['id']))
        else:
            if same_run:
                db.execute("UPDATE sampling_periods SET end_at=? WHERE id=?", (ts, previous['id']))
            db.execute("""INSERT INTO sampling_periods VALUES(NULL,?,?,?,?,?,NULL,1,?,?,?,?,?)""",
                       (self.run, state, reason, ts, ts, len(omitted), amount, free, used, budget))


def merge_metrics(totals: dict, values: dict) -> None:
    for key, value in values.items():
        if key.startswith("min_"):
            totals[key] = min(totals.get(key, value), value)
        elif key.startswith("peak_"):
            totals[key] = max(totals.get(key, 0), value)
        else:
            totals[key] = totals.get(key, 0) + value


def history(store, section: str, start: str, end: str, limit: int = 100, offset: int = 0) -> dict:
    left, right = datetime.fromisoformat(start), datetime.fromisoformat(end)
    if (left.tzinfo is None or right.tzinfo is None or left >= right or
            not 1 <= limit <= 500 or not 0 <= offset <= 1_000_000):
        raise ValueError("Use ordered offset timestamps, limit 1–500 and a nonnegative offset")
    if section == 'periods':
        table = 'sampling_periods'
        stmt = """SELECT * FROM sampling_periods WHERE julianday(start_at)<julianday(?)
            AND (julianday(end_at)>julianday(?) OR julianday(last_at)>=julianday(?))
            ORDER BY id DESC"""
        args = [right.isoformat(), left.isoformat(), left.isoformat()]
    elif section == 'metrics':
        table = 'runtime_minutes'
        stmt = "SELECT * FROM runtime_minutes WHERE minute+60>? AND minute<? ORDER BY minute DESC,run"
        args = [left.timestamp(), right.timestamp()]
    else:
        raise ValueError("Unknown history section")
    present = store.has_table(table)
    rows = []
    if present:
        with closing(store.connect()) as db:
            rows = [dict(row) for row in db.execute(stmt + " LIMIT ? OFFSET ?", (*args, limit + 1, offset))]
        if section == 'metrics':
            for row in rows:
                row['metrics'] = json.loads(row['metrics'])
    return {"section": section, "rows": rows[:limit], "history_available": present,
            "range": "whole_intersecting_periods" if section == "periods" else "whole_intersecting_minutes",
            "next_offset": offset + limit if len(rows) > limit else None}
