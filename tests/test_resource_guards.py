"""Synthetic pressure and response boundaries. No controller or real disk filling."""
import io
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from dataclasses import replace
from datetime import datetime, timezone, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from clash_verge_monitor.__main__ import main
from clash_verge_monitor.client import MihomoClient, ControllerConfig
from clash_verge_monitor.monitor import DeltaComputer, Sampler
from clash_verge_monitor.store import LedgerStore
from clash_verge_monitor.overview import render_accounting
from clash_verge_monitor.health import inspect_health
from clash_verge_monitor.service import build_launchd_plist
from test_monitor import snapshot
from test_skill_scripts import BOOTSTRAP, ROOT, run_json


GiB = 1024**3


class GuardTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "ledger.sqlite"
        self.now = datetime.now(timezone.utc)
        self.day = self.now.date().isoformat()
        self.disk = SimpleNamespace(free=10*GiB)
        self.enterContext(patch("clash_verge_monitor.accounting.shutil.disk_usage", return_value=self.disk))

    def rows(self):
        item = replace(snapshot("sample", 20, 80), started_at=self.now)
        return DeltaComputer().compute([item], self.now, since=self.now)

    def test_low_disk_keeps_rollups_then_resumes(self):
        store = LedgerStore(self.path)
        store.record_deltas(self.rows())
        self.disk.free = 4*GiB-1
        store.record_sample(self.now, self.rows(), interval=1, covered=1, core_delta=(20, 80))
        self.assertEqual(store.raw_delta_count(), 1)
        report = store.accounting(self.day, self.day)
        self.assertEqual(report["summary_only_bytes"], 100)
        self.assertEqual(report["storage"]["raw_budget_bytes"], 4*GiB)
        self.assertEqual(report["storage"]["write_mode"], "summary_only")
        self.assertEqual(report["detail_omissions"][0]["reason"], "low_disk")
        self.disk.free = 4*GiB
        store.record_deltas(self.rows())
        self.assertEqual(store.raw_delta_count(), 2)
        self.assertEqual(store.daily_total(self.day)["total_bytes"], 300)
        with closing(store.connect()) as c:
            for table in ("hourly_traffic", "daily_host"):
                self.assertEqual(c.execute(f"SELECT sum(upload_bytes+download_bytes) FROM {table}").fetchone()[0], 300)
        self.assertEqual(store.accounting(self.day, self.day)["summary_only_bytes"], 100)

    def test_batch_crossing_budget_is_rolled_back(self):
        store = LedgerStore(self.path)
        store.record_deltas(self.rows())
        used = store.accounting(self.day, self.day)["storage"]["used_bytes"]
        store = LedgerStore(self.path, raw_budget_bytes=used+4096)
        store.record_deltas([replace(self.rows()[0], rule="x"*32768)])
        self.assertEqual(store.raw_delta_count(), 1)
        self.assertEqual(store.daily_total(self.day)["total_bytes"], 200)
        report = store.accounting(self.day, self.day)
        self.assertEqual(report["detail_omissions"][0]["reason"], "raw_budget")

    def test_critical_space_skips_controller_and_resets_baseline(self):
        store = LedgerStore(self.path)
        client = Mock(identity="fixture", last_totals=None, resolved_controller="fixture")
        client.connection_snapshots.side_effect = [[snapshot("id", n, 0)] for n in (1, 200, 210)]
        sampler = Sampler(client, store)
        sampler.sample_once(self.now)
        self.disk.free = GiB-1
        before = self.path.read_bytes()
        with self.assertRaises(OSError):
            sampler.sample_once(self.now+timedelta(seconds=1))
        self.assertEqual(client.connection_snapshots.call_count, 1)
        self.assertEqual(before, self.path.read_bytes())
        self.assertEqual(store.accounting(self.day, self.day)["storage"]["write_mode"], "paused")
        self.disk.free = 8*GiB
        sampler.sample_once(self.now+timedelta(seconds=2))
        sampler.sample_once(self.now+timedelta(seconds=3))
        self.assertEqual(store.daily_total(self.day)["total_bytes"], 10)

    def test_interval_rejected_before_side_effects(self):
        for value in (0.01, 0.99, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                Sampler(object(), object(), interval=value)
            for op in ("run", "install-service"):
                args = [op, "--interval", str(value), "--database", str(self.path)]
                if op == "install-service":
                    args += ["--no-load", "--plist", str(self.path.with_suffix(".plist"))]
                with patch.object(Sampler, "run_forever"), redirect_stdout(io.StringIO()):
                    self.assertNotEqual(main(args), 0)
                self.assertFalse(self.path.exists())
                self.assertFalse(self.path.with_suffix(".plist").exists())

    def test_http_and_unix_read_only_bounded_responses(self):
        for address, constructor in (("/isolated/test.sock", "UnixHTTPConnection"),
                                     ("http://127.0.0.1:1", "http.client.HTTPConnection")):
            for declared, body in ((9, b""), (None, b"123456789"), (8, b"{}"), (8, b'{"x":10}')):
                with self.subTest(address=address, declared=declared, body=body), \
                     patch("clash_verge_monitor.client." + constructor) as mock, \
                     patch("clash_verge_monitor.client.MAX_RESPONSE_BYTES", 8, create=True):
                    response = mock.return_value.getresponse.return_value
                    response.status = 200
                    response.length = declared
                    response.read.side_effect = io.BytesIO(body).read
                    client = MihomoClient(ControllerConfig(address))
                    if declared == len(body):
                        self.assertEqual(client.raw_connections(), {"x": 10})
                    else:
                        with self.assertRaises(ValueError):
                            client.raw_connections()
                    response.close.assert_called_once()
                    mock.return_value.close.assert_called_once()
                    if declared == 9:
                        response.read.assert_not_called()
                    else:
                        response.read.assert_called_once_with(9)

    def test_health_reports_pressure_and_unavailable_volume(self):
        store = LedgerStore(self.path)
        self.disk.free = GiB
        store.record_sample(self.now, self.rows(), interval=1)
        probe = Mock(side_effect=AssertionError("must not probe"))
        state, warnings, _ = inspect_health(self.path, ControllerConfig(), controller_probe=probe, service_label=None)
        self.assertTrue(state["sampling_ready"])
        self.assertIn("low_disk", [w["code"] for w in warnings])
        self.assertIn("1 条增量仅计入汇总", render_accounting(store, self.day, self.day))
        with patch("clash_verge_monitor.accounting.shutil.disk_usage", side_effect=OSError):
            state, warnings, _ = inspect_health(self.path, ControllerConfig(), controller_probe=probe, service_label=None)
            self.assertTrue(state["database"]["readable"])
            self.assertFalse(state["sampling_ready"])
            self.assertIn("storage_paused", [w["code"] for w in warnings])
            self.assertIn("无法读取", render_accounting(store, self.day, self.day))
            with self.assertRaises(OSError):
                store.record_sample(self.now, [], interval=1)
        probe.assert_not_called()

    def test_cold_start_and_failure_backoff(self):
        self.disk.free = 0
        with self.assertRaises(OSError):
            LedgerStore(self.path)
        self.assertFalse(self.path.exists())
        self.disk.free = 8*GiB
        store = LedgerStore(self.path)
        self.disk.free = 0
        delays, warnings = [], []
        def stop(delay):
            delays.append(delay)
            if len(delays) == 2:
                raise StopIteration
        client = Mock()
        with self.assertRaises(StopIteration):
            Sampler(client, store).run_forever(sleep=stop, error_writer=warnings.append)
        client.connection_snapshots.assert_not_called()
        self.assertEqual(delays, [30, 30])
        self.assertEqual(len(warnings), 1)

    def test_oversize_is_visible_without_committing_a_false_zero(self):
        store = LedgerStore(self.path)
        client = MihomoClient(ControllerConfig("/isolated/test.sock"))
        with patch("clash_verge_monitor.client.UnixHTTPConnection") as mock:
            response = mock.return_value.getresponse.return_value
            response.status = 200
            response.length = 8*1024**2 + 1
            with self.assertRaises(ValueError):
                Sampler(client, store).sample_once(self.now)
            response.read.assert_not_called()
        state = store.sampling_state()
        self.assertEqual(state["error"], "ControllerResponseError")
        self.assertIsNone(state["last_success"])

    def test_install_boundaries_reject_tiny_or_nonfinite_intervals(self):
        root = self.path.parent
        for interval, backoff in ((0.25, 30), (1, float("nan")), (float("inf"), 30)):
            with self.assertRaises(ValueError):
                build_launchd_plist("fixture", "python", str(root), str(self.path),
                                    "auto", interval, "out", "err", max_backoff=backoff)
            process, result = run_json(BOOTSTRAP, "install", "--source", ROOT,
                                       "--app-root", root/"app", "--launch-agents-dir", root/"agents",
                                       "--interval", interval, "--max-backoff", backoff, "--dry-run")
            self.assertFalse(result["ok"])
            self.assertNotEqual(process.returncode, 0)
            self.assertFalse((root/"app").exists())
