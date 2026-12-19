"""Separate controller reconciliation, process ownership and storage evidence."""

from collections import Counter
from contextlib import closing
from datetime import date
import shutil
import sqlite3


DEFAULT_RAW_DAYS = 14


def validate_raw_days(days: int) -> int:
    if type(days) is not int or not 1 <= days <= 3650:
        raise ValueError("raw days must be 1–3650")
    return days


def allocation(db: sqlite3.Connection) -> tuple[int, int]:
    size = db.execute("PRAGMA page_size").fetchone()[0]
    pages = db.execute("PRAGMA page_count").fetchone()[0]
    free = db.execute("PRAGMA freelist_count").fetchone()[0]
    return size * pages, size * free


def detail_allowed(db: sqlite3.Connection, rows, budget: int | None) -> bool:
    """Check once per sample. Keep all aggregates even when raw detail is paused."""
    if not rows:
        return False
    allocated, free = allocation(db)
    keep = budget is None or allocated - free < budget
    groups = Counter()
    for r in rows:
        groups[r.date, r.owner_source] += r.upload_bytes + r.download_bytes
    for (day, source), amount in groups.items():
        db.execute("""INSERT INTO ownership_daily VALUES(?,?,?,?)
            ON CONFLICT(day,source) DO UPDATE SET bytes=bytes+excluded.bytes,
            summary_only=summary_only+excluded.summary_only""",
                   (day, source, amount, 0 if keep else amount))
    db.execute("""INSERT INTO storage_days VALUES(?,?,?,?)
        ON CONFLICT(day) DO UPDATE SET allocated=excluded.allocated,
        reusable=excluded.reusable,budget=excluded.budget""",
               (rows[-1].date, allocated, free, budget))
    return keep


def storage(store) -> dict:
    """Constant-size reads on the dashboard; never scan the raw ledger."""
    with closing(store.connect()) as c:
        allocated, free = allocation(c)
        raw_days = None
        if store.has_table("raw_retention"):
            row = c.execute("SELECT days FROM raw_retention WHERE id=1").fetchone()
            if row:
                raw_days = row[0]
        samples = []
        if store.has_table("storage_days"):
            samples = [dict(r) for r in c.execute(
                "SELECT * FROM storage_days ORDER BY day DESC LIMIT 31")]
    budget = samples[0]["budget"] if samples else None
    used = allocated - free
    growth = None
    if len(samples) > 1:
        first, last = samples[-1], samples[0]
        elapsed = (date.fromisoformat(last["day"]) - date.fromisoformat(first["day"])).days
        growth = round((last["allocated"] - first["allocated"]) / elapsed)
    available = shutil.disk_usage(store.path.parent).free
    return {
        "raw_days": raw_days,
        "compact_headroom_bytes": 2 * allocated,
        "compact_space_ok": available >= 2 * allocated,
        "allocated_bytes": allocated, "reusable_bytes": free, "used_bytes": used,
        "filesystem_free_bytes": available,
        "raw_budget_bytes": budget, "last_write_date": samples[0]["day"] if samples else None,
        "detail_over_budget": budget is not None and used >= budget,
        "average_daily_growth_bytes": growth, "observations": samples,
    }


def check_compact_space(store) -> None:
    # https://www.sqlite.org/lang_vacuum.html#how_vacuum_works
    if not storage(store)["compact_space_ok"]:
        raise ValueError("Compaction needs free space for twice the allocated ledger size. No rows were deleted.")


def breakdown(store) -> dict:
    """Opt-in scan of SQLite pages, including indexes, never run by health."""
    with closing(store.connect()) as c:
        try:
            rows = c.execute("""SELECT s.tbl_name, sum(d.pgsize)
                FROM dbstat AS d JOIN sqlite_schema AS s ON s.name=d.name
                WHERE d.aggregate=1 GROUP BY s.tbl_name ORDER BY sum(d.pgsize) DESC""").fetchall()
        except sqlite3.OperationalError as err:
            if "no such table" in str(err) or "no such column" in str(err):
                return {"status": "unsupported"}
            raise
    return {"status": "available", "table_and_index_bytes": dict(rows)}


def accounting(store, start: str, end: str) -> dict:
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    if first.isoformat()!=start or last.isoformat()!=end or first > last or (last-first).days > 366:
        raise ValueError("Choose a range of 1–367 days")
    with closing(store.connect()) as c:
        total, unknown = c.execute("""SELECT COALESCE(sum(upload_bytes+download_bytes),0),
            COALESCE(sum(CASE WHEN process='unknown' THEN upload_bytes+download_bytes END),0)
            FROM daily_process WHERE date BETWEEN ? AND ?""", (start, end)).fetchone()
        sources = {}
        suppressed = 0
        if store.has_table("ownership_daily"):
            for source, amount, omitted in c.execute("""SELECT source,sum(bytes),sum(summary_only)
                    FROM ownership_daily WHERE day BETWEEN ? AND ? GROUP BY source""", (start,end)):
                sources[source] = amount
                suppressed += omitted
    return {
        "start": start, "end": end, "scope": "all_routes", "recorded_bytes": total,
        "unknown_bytes": unknown, "known_bytes": total - unknown,
        "unknown_ratio": unknown / total if total else None,
        "source_bytes": sources, "source_not_recorded_bytes": max(0, total - sum(sources.values())),
        "summary_only_bytes": suppressed, "meter": store.meter_comparison(start, end),
        "storage": storage(store),
    }


def retention_impact(store, cutoff: str) -> dict:
    """Give a scale estimate from sampled row sizes, not a promised VACUUM saving."""
    store._validate_retention_date(cutoff)
    with closing(store.connect()) as c:
        count = c.execute("SELECT count(*) FROM traffic_deltas WHERE date<?", (cutoff,)).fetchone()[0]
        # Approximate payload only. Exclude indexes and SQLite page overhead.
        sizes = []
        for order, limit in (("ASC", min(128,count)), ("DESC", max(0,min(128,count-128)))):
            sizes.extend(r[0] for r in c.execute(f"""SELECT length(CAST(
                ts||date||connection_id||process||host||destination_ip||source_ip||
                network||connection_type||chains_json||rule AS BLOB))
                FROM traffic_deltas WHERE date<? ORDER BY date {order},ts {order} LIMIT ?""", (cutoff,limit)))
    return {"before": cutoff, "matching_raw_rows": count,
            "estimated_text_bytes": round(count * sum(sizes) / len(sizes)) if sizes else 0,
            "sample_rows": len(sizes),
            "preserved": ["daily_process", "daily_host", "hourly_traffic"],
            "affected": ["connections", "minutes", "rules", "paths", "attribution"],
            "note": "Text payload estimate from both range ends. Indexes, page overhead and actual reclaimable space differ."}
