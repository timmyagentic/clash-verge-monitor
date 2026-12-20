"""In-memory clients, short-lived fixtures, no network or host process lookup."""
import logging
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from clash_verge_monitor.agent_api import query_response
from clash_verge_monitor.client import ControllerConfig, ControllerResponseError, MihomoClient
from clash_verge_monitor.service_log import ServiceLog, service_log
from clash_verge_monitor.monitor import Sampler
from clash_verge_monitor.store import LedgerStore


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.free = SimpleNamespace(free=8*1024**3)
        self.enterContext(patch("clash_verge_monitor.accounting.shutil.disk_usage", return_value=self.free))
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.db = Path(tmp) / "ledger.sqlite"
        self.store = LedgerStore(self.db)
        self.client = MihomoClient(ControllerConfig("/no-controller.sock"))
        self.now = datetime(2026, 12, 20, 10, 4, 1, tzinfo=timezone.utc)
        self.day = self.now.date().isoformat()
        self.items = [{"id": "one", "metadata": {"sourceIP": "127.0.0.1", "sourcePort": "44301",
                      "destinationPort": "443", "network": "tcp", "host": "test.example"}}]
        self.client.raw_connections = Mock(side_effect=lambda: {"connections": self.items})
        self.lookup = Mock(return_value="Editor")
        self.capture = Mock(return_value=self.lookup)
        self.sampler = Sampler(self.client, self.store, process_lookup_factory=self.capture)

    def sample(self, seconds):
        self.items[0]["download"] = 100*seconds
        self.sampler.sample_once(self.now + timedelta(seconds=seconds))

    def history(self, section="periods", start=0, end=120):
        return query_response("history", LedgerStore(self.db, read_only=True), section=section,
            start=(self.now+timedelta(seconds=start)).isoformat(),
            end=(self.now+timedelta(seconds=end)).isoformat())["data"]["rows"]

    def test_stable_owner_does_not_take_process_table_every_second(self):
        for sec in range(8):
            self.sample(sec)
        self.assertEqual(self.capture.call_count, 1)
        self.assertEqual(self.store.daily_total("2026-12-20")["total_bytes"], 700)
        self.assertEqual(self.store.daily_process("2026-12-20")[0]["process"], "Editor")

    def test_mid_window_summary_only_and_recovery(self):
        self.sample(0)
        self.free.free = 2*1024**3
        for sec in range(1, 6):
            self.sample(sec)
        self.free.free = 8*1024**3
        self.sample(6)
        rows = self.history(start=2, end=4)
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["reason"], rows[0]["omitted_rows"], rows[0]["omitted_bytes"]),
                         ("low_disk", 5, 500))
        self.assertEqual(rows[0]["end_at"], (self.now+timedelta(seconds=6)).isoformat())
        self.assertEqual(self.store.raw_delta_count(), 1)
        self.assertEqual(self.store.daily_total("2026-12-20")["total_bytes"], 600)

    def test_busy_rolls_back_and_next_sample_counts_once(self):
        self.sample(0)
        with closing(sqlite3.connect(self.db)) as holder:
            holder.execute("BEGIN IMMEDIATE")
            with self.assertRaises(sqlite3.OperationalError):
                self.sample(1)
            holder.rollback()
        self.sample(2)
        self.sample(3)
        self.assertEqual(self.store.daily_total("2026-12-20")["total_bytes"], 300)
        periods = self.history()
        self.assertEqual([r['state'] for r in periods], ["full", "storage_blocked", "full"])
        self.assertEqual(periods[1]["reason"], "sqlite_busy")
        self.assertEqual(self.store.coverage("2026-12-20", "2026-12-20")["covered_seconds"], 1)
        metrics = self.history("metrics")[0]["metrics"]
        self.assertEqual(metrics["failed_writes"], 1)
        self.assertEqual(metrics["cycles"], 3)
        self.assertGreater(metrics["acquire_us"], 0)
        self.assertLess(metrics["acquire_us"], 3000000)
        for phase in ("controller_us", "lookup_us", "compute_us", "write_us", "rotation_us",
                      "cycle_us", "cpu_us", "peak_rss_bytes", "min_free_bytes"):
            self.assertIn(phase, metrics)

    def test_different_blockers_keep_their_own_boundaries(self):
        self.sample(0)
        with closing(sqlite3.connect(self.db)) as holder:
            holder.execute("BEGIN IMMEDIATE")
            with self.assertRaises(sqlite3.OperationalError):
                self.sample(1)
            holder.rollback()
        self.free.free = 0
        with self.assertRaises(OSError):
            self.sample(2)
        self.free.free = 8 * 1024**3
        self.sample(3)
        recovery, paused, blocked, normal = self.history()
        self.assertEqual(blocked["reason"], "sqlite_busy")
        self.assertEqual(paused["reason"], "critical_disk")
        self.assertEqual(blocked["end_at"], paused["start_at"])
        self.assertEqual(paused["end_at"], recovery["start_at"])
        self.assertEqual(normal["end_at"], blocked["start_at"])
        metrics = self.history("metrics")[0]["metrics"]
        self.assertGreater(metrics["peak_acquire_us"], 0)
        self.assertLessEqual(metrics["peak_acquire_us"], metrics["acquire_us"])

    def test_pause_records_gap_and_restarts_baseline(self):
        self.sample(0)
        self.free.free = 12345
        with self.assertRaises(OSError):
            self.sample(1)
        self.free.free = 8*1024**3
        self.sample(2)
        self.sample(3)
        self.assertEqual(self.store.daily_total(self.day)["total_bytes"], 100)
        paused = self.history()[1]
        self.assertEqual((paused["state"], paused["reason"], paused["min_free_bytes"]),
                         ("paused", "critical_disk", 12345))

    def test_lookup_limit_metadata_and_identity_loss(self):
        self.items[0]["metadata"]["process"] = "App"
        self.sample(0)
        del self.items[0]["metadata"]["process"]
        self.sample(1)
        self.capture.assert_not_called()
        self.items[0]["id"] = "new"
        self.sample(2)
        self.items[0]["id"] = "newer"
        self.sample(3)
        self.sample(4)
        self.assertEqual(self.capture.call_count, 1)
        self.assertEqual(self.store.daily_process(self.day)[0]["total_bytes"], 100)
        self.assertEqual({r["process"] for r in self.store.daily_process(self.day)}, {"App", "unknown"})

    def test_negative_cache_and_remote_controller(self):
        self.lookup.return_value = None
        with patch("clash_verge_monitor.monitor.time.monotonic", return_value=100) as clock:
            self.sample(0)
            clock.return_value = 106
            self.sample(1)
            self.assertEqual(self.capture.call_count, 1)
            clock.return_value = 131
            self.sample(2)
            self.assertEqual(self.capture.call_count, 2)
        self.client.config = ControllerConfig("http://192.0.2.1:1")
        self.items[0]["id"] = "remote"
        self.sample(3)
        self.assertEqual(self.capture.call_count, 2)

    def test_budget_and_response_rejection_are_distinct(self):
        self.store.raw_budget_bytes = 1
        self.sample(0)
        self.sample(1)
        self.client.raw_connections.side_effect = ControllerResponseError("private response")
        with self.assertRaises(ControllerResponseError):
            self.sample(2)
        self.client.raw_connections.side_effect = lambda: {"connections": self.items}
        self.sample(3)
        rows = self.history()
        self.assertEqual([r["reason"] for r in rows], ["raw_budget", "ControllerResponseError", "raw_budget"])
        self.assertEqual(rows[1]["state"], "response_rejected")
        self.assertNotIn("private response", str(rows))
        self.assertEqual((rows[2]["omitted_rows"], rows[2]["omitted_bytes"]), (1, 100))
        self.assertEqual(self.store.daily_total(self.day)["total_bytes"], 100)

    def test_gap_and_restart_do_not_extend_last_sample(self):
        self.sample(0)
        self.sample(30)
        self.assertEqual([r["state"] for r in self.history(start=2, end=20)], ["gap"])
        self.sampler = Sampler(self.client, self.store, process_lookup_factory=self.capture)
        self.sample(40)
        self.assertEqual(self.history(start=31, end=38), [])
        rows = self.history()
        self.assertIsNone(rows[1]["end_at"])
        self.assertNotEqual(rows[0]["run"], rows[1]["run"])
        self.assertEqual(rows[2]["reason"], "sampling_gap")
        read = LedgerStore(self.db, read_only=True)
        args = dict(section="periods", start=self.now.isoformat(), end="2026-12-20T18:06:00+08:00")
        result = query_response("history", read, **args, limit=2)["data"]
        self.assertEqual(result["next_offset"], 2)
        page = query_response("history", read, **args, limit=2, offset=result["next_offset"])["data"]
        self.assertEqual(result["rows"] + page["rows"], rows)
        self.assertIsNone(page["next_offset"])
        with self.assertRaises(ValueError):
            query_response("history", read, **args, limit=501)
        with self.assertRaises(ValueError):
            query_response("history", read, **{**args, "start": "2026-12-20"})

    def test_flapping_storage_keeps_a_bounded_explicit_mixed_tail(self):
        for second in range(65):
            self.sampler.history.missed(self.now + timedelta(seconds=second),
                                        "sqlite_busy" if second % 2 else "space_unknown")
        self.assertEqual(len(self.sampler.history.pending), 60)
        self.sample(65)
        periods = self.history()
        self.assertEqual(periods[1]["reason"], "mixed_storage_gap")
        self.assertEqual(sum(p["samples"] for p in periods[1:]), 65)

    def test_long_pause_has_bounded_backlog_and_labels_drops(self):
        self.free.free = 0
        for minute in range(62):
            with self.assertRaises(OSError):
                self.sample(60 * minute)
        self.client.raw_connections.assert_not_called()
        self.assertEqual(len(self.sampler.history.minutes), 60)
        self.free.free = 8 * 1024**3
        self.sample(62 * 60)
        metrics = self.history("metrics", end=64 * 60)
        self.assertEqual(sum(m["metrics"].get("discarded_cycles", 0) for m in metrics), 2)
        self.assertEqual(self.history(end=64 * 60)[1]["samples"], 62)

    def test_reader_limits_contention_and_interrupts_expensive_queries(self):
        reader = LedgerStore(self.db, read_only=True)
        with patch("clash_verge_monitor.store.time.monotonic", return_value=0) as clock:
            with closing(reader.connect()) as db:
                self.assertEqual(db.execute("PRAGMA busy_timeout").fetchone()[0], 500)
                self.assertTrue(db.execute("PRAGMA query_only").fetchone()[0])
                clock.return_value = 11
                with self.assertRaisesRegex(sqlite3.OperationalError, "interrupted"):
                    db.execute("""WITH RECURSIVE t(n) AS (SELECT 1 UNION ALL
                                  SELECT n+1 FROM t WHERE n<10000) SELECT sum(n) FROM t""")

    def test_new_run_prunes_only_expired_diagnostics(self):
        self.sample(0)
        self.sample(1)
        self.sampler = Sampler(self.client, self.store, process_lookup_factory=self.capture)
        self.sample(95 * 86400)
        self.assertEqual(self.history("metrics"), [])
        self.assertEqual(self.history(), [])
        self.assertEqual(self.store.daily_total(self.day)["total_bytes"], 100)

    def test_service_messages_coalesce_rotate_and_survive_io_failure(self):
        path = self.db.parent / "service.log"
        with service_log(str(path)) as logger:
            logger.warning("sampler error; retrying in 1s")
            logger.warning("sampler error; retrying in 2s")
            logger.warning("resumed")
        self.assertIn("repeated 1 times", path.read_text())
        self.assertNotIn("in 2s", path.read_text())
        handler = ServiceLog(str(path), max_bytes=110, backups=3)
        self.addCleanup(handler.close)
        for i in range(25):
            handler.emit(logging.makeLogRecord({"msg": "a diagnostic message %d" % i}))
        self.assertEqual(len(list(path.parent.glob("service.log*"))), 4)
        self.assertLessEqual(path.stat().st_size, 110)
        self.assertEqual(path.stat().st_mode & 0o077, 0)
        with patch.object(handler, "shouldRollover", side_effect=OSError):
            handler.emit(logging.makeLogRecord({"msg": "disk full"}))
