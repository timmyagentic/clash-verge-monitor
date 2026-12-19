import json
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from clash_verge_monitor.agent_api import query_response
from clash_verge_monitor.anomalies import detect_anomalies
from clash_verge_monitor.audit import audit_traffic, parse_case_id
from clash_verge_monitor.models import ConnectionSnapshot
from clash_verge_monitor.monitor import Sampler
from clash_verge_monitor.store import LedgerStore


class Client:
    counter = 0

    def connection_snapshots(self, **kwargs):
        self.counter += 1
        return [ConnectionSnapshot.from_api_item({
            "id": "example", "upload": self.counter, "download": self.counter * 100,
            "chains": ["Exit"], "metadata": {"host": "cdn.example", "type": "Tun", "network": "tcp"},
        })]


class PathEvidenceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "ledger.sqlite"
        self.profile = Path(tmp.name) / "profile.json"
        self.store = LedgerStore(self.path)
        self.now = datetime(2026, 1, 2, tzinfo=timezone.utc)

    def query(self, by):
        return query_response("explore", LedgerStore(self.path, read_only=True),
                              start="2026-01-02", end="2026-01-02", by=by)["data"]

    def test_unknown_is_not_an_application(self):
        client = Client()
        sampler = Sampler(client, self.store)
        sampler.sample_once(self.now)
        client.counter = 10_000_000
        sampler.sample_once(self.now + timedelta(seconds=1))
        data, _, _ = audit_traffic(self.store, "2026-01-02")
        self.assertIn("unknown_process_ratio", [c["code"] for c in data["cases"]])
        self.assertFalse([c for c in data["cases"] if c["code"] in ("new_process", "high_process_usage")])
        alerts = detect_anomalies(self.store, "2026-01-02", 1, .25, 3)
        self.assertNotIn("high_process_usage", {a.code for a in alerts})
        self.assertIn("unknown_process_ratio", {a.code for a in alerts})
        with self.assertRaises(ValueError):
            parse_case_id("v3-20260102-7d-30d-123456789abc")

    def test_legacy_rows_remain_observed_only(self):
        sampler = Sampler(Client(), self.store)
        sampler.sample_once(self.now)
        sampler.sample_once(self.now + timedelta(seconds=1))
        row = self.query("path")["rows"][0]
        self.assertEqual(row["observed_chain"], ["Exit"])
        self.assertIsNone(row["configured_path"])
        self.assertEqual(self.query("attribution")["rows"][0]["total_bytes"], 101)

    def test_changed_and_invalid_profile_never_overwrite_history(self):
        from clash_verge_monitor.paths import Profile
        self.profile.write_text(json.dumps({"proxies": [
            {"name": "Exit", "dialer-proxy": "Relay", "password": "fixture-only"},
            {"name": "Relay"}]}))
        sampler = Sampler(Client(), self.store, profile=Profile(self.profile))
        sampler.sample_once(self.now)
        sampler.sample_once(self.now + timedelta(seconds=1))
        self.profile.write_text("invalid")
        sampler.sample_once(self.now + timedelta(seconds=2))
        self.profile.write_text('{"proxies":[{"name":"Exit","dialer-proxy":"Exit"}]}')
        sampler.sample_once(self.now + timedelta(seconds=3))
        data = self.query("path")
        self.assertEqual(data["totals"]["total_bytes"], 303)
        self.assertEqual(self.query("chain")["rows"][0]["subject"], '["Exit"]')
        self.assertEqual(len(data["rows"]), 2)
        configured = next(r for r in data["rows"] if r["configured_path"])
        self.assertEqual(configured["configured_path"], ["Relay", "Exit"])
        self.assertEqual(configured["total_bytes"], 101)
        self.assertNotIn(b"fixture-only", self.path.read_bytes())
        self.assertEqual(self.store.delete_raw_before("2026-01-03"), 3)
        with closing(self.store.connect()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM delta_paths").fetchone()[0], 0)
        self.assertEqual(self.query("path")["retained_detail"]["status"], "partial")
