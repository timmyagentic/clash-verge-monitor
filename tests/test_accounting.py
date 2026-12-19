import tempfile
import unittest
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from clash_verge_monitor.agent_api import query_response
from clash_verge_monitor.monitor import DeltaComputer
from clash_verge_monitor.process_lookup import ProcessTable, SocketOwner
from clash_verge_monitor.store import LedgerStore
from test_monitor import snapshot


class AccountingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'ledger.sqlite'
        self.now = datetime(2026, 12, 1, 1, tzinfo=timezone.utc)
        self.day = self.now.date().isoformat()

    def test_reused_id_does_not_inherit_owner_or_counters(self):
        computer = DeltaComputer()
        computer.compute([snapshot("id", 100, 100)], self.now)
        later = self.now + timedelta(seconds=1)
        new = replace(snapshot("id", 200, 400, "unknown"), started_at=later, source_port=43000)
        rows = computer.compute([new], later, since=self.now)
        self.assertEqual((rows[0].process, rows[0].download_bytes), ("unknown", 400))

    def test_no_cross_device_port_guess(self):
        table = ProcessTable([SocketOwner("Local", "tcp", "127.0.0.1", 3000)])
        self.assertIsNone(table.lookup("192.0.2.7", 3000, "tcp"))
        self.assertEqual(table.lookup("198.18.0.1", 3000, "tcp"), "Local")

    def test_detail_budget_keeps_aggregates_and_separates_meter_gap(self):
        store = LedgerStore(self.path, raw_budget_bytes=1)
        computer = DeltaComputer()
        rows = computer.compute([replace(snapshot("one", 20, 80, "unknown"), started_at=self.now)],
                                self.now, since=self.now)
        store.record_sample(self.now, rows, interval=1, covered=1, core_delta=(25, 85))
        self.assertEqual(store.raw_delta_count(), 0)
        self.assertEqual(store.daily_total(self.day)["total_bytes"], 100)
        read = LedgerStore(self.path, read_only=True)
        data = query_response("explore", read, start=self.day, end=self.day, by="connection")["data"]
        self.assertEqual(data["retained_detail"]["status"], "partial")
        self.assertEqual(data["data_status"], "indeterminate_zero")
        report = read.accounting(self.day, self.day)
        self.assertEqual(report["meter"]["difference_bytes"], 10)
        self.assertEqual(report["unknown_bytes"], 100)
        self.assertEqual(report["summary_only_bytes"], 100)
        self.assertEqual(report["known_bytes"], 0)
        self.assertEqual(report["storage"]["raw_budget_bytes"], 1)
        self.assertEqual(query_response("explore", read, start=self.day, end=self.day)["data"]["totals"]["total_bytes"], 100)

    def test_negative_comparison_and_no_comparison_are_distinct(self):
        store = LedgerStore(self.path)
        self.assertIsNone(store.accounting(self.day,self.day)["meter"]["difference_bytes"])
        item = replace(snapshot("one", 22, 90), started_at=self.now)
        rows = DeltaComputer().compute([item], self.now, since=self.now)
        store.record_sample(self.now, rows, interval=1, core_delta=(20, 80))
        self.assertEqual(store.accounting(self.day, self.day)["meter"]["difference_bytes"], -12)
        self.assertEqual(store.raw_delta_count(), 1)

    def test_disabled_budget_does_not_remove_existing_detail(self):
        store = LedgerStore(self.path)
        item = replace(snapshot("one", 22, 90), started_at=self.now)
        rows = DeltaComputer().compute([item], self.now, since=self.now)
        store.record_deltas(rows)
        small = LedgerStore(self.path, raw_budget_bytes=1)
        small.record_deltas(rows)
        self.assertEqual(small.raw_delta_count(),1)
        self.assertEqual(small.daily_total(self.day)['total_bytes'],224)
        with closing(store.connect()) as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0],2)

    def test_insufficient_compaction_space_prevents_any_deletion(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        from clash_verge_monitor.maintenance import retention
        store = LedgerStore(self.path)
        item = replace(snapshot("one", 40, 90), started_at=self.now)
        store.record_deltas(DeltaComputer().compute([item], self.now, since=self.now))
        config = self.path.with_suffix(".toml")
        config.write_text("[retention]\ncompact=true\n")
        with patch("clash_verge_monitor.accounting.shutil.disk_usage", return_value=SimpleNamespace(free=0)):
            with self.assertRaises(ValueError):
                store.compact_raw_before("2027-01-01")
            with self.assertRaises(ValueError):
                retention(store, config, apply=True, today=self.now.date()+timedelta(days=60))
        self.assertEqual(store.raw_delta_count(), 1)

    def test_sources_and_profile_are_readable_after_backup(self):
        from clash_verge_monitor.maintenance import backup_database, restore_database, retention
        store = LedgerStore(self.path)
        item = replace(snapshot("one", 22, 90), started_at=self.now)
        rows = DeltaComputer().compute([item], self.now, since=self.now,
                                       paths={"Proxy": ("fixture", '["HK","Proxy"]')})
        store.record_sample(self.now,rows,interval=1)
        backup = self.path.with_suffix(".backup")
        target = self.path.with_suffix(".restored")
        backup_database(self.path, backup)
        restore_database(backup, target, apply=True)
        restored = LedgerStore(target)
        self.assertEqual(restored.accounting(self.day,self.day)["source_bytes"], {"metadata":112})
        plan = retention(restored, today=self.now.date()+timedelta(days=60))
        self.assertEqual(plan["raw_rows"], 1)
        self.assertEqual(restored.raw_delta_count(),1)
        res = restored.compact_raw_before("2027-01-01")
        self.assertEqual(res["deleted_raw_rows"],1)
        self.assertEqual(restored.daily_total(self.day)["total_bytes"],112)
        self.assertEqual(store.raw_delta_count(),1)
        with closing(restored.connect()) as db:
            self.assertEqual(db.execute("select count(*) from delta_paths").fetchone()[0],0)
            self.assertEqual(db.execute("PRAGMA quick_check").fetchone()[0],"ok")

    def test_remote_core_never_guesses_local_owner(self):
        from clash_verge_monitor.client import MihomoClient, ControllerConfig
        class Client(MihomoClient):
            def raw_connections(self):
                return {"connections":[{"id":"a","metadata":{"sourceIP":"198.18.0.1","sourcePort":5000}}]}
        client = Client(ControllerConfig(controller="http://192.0.2.1:9090"))
        items = client.connection_snapshots(process_lookup_factory=lambda:self.fail("read local sockets"))
        self.assertEqual(items[0].process, "unknown")

    def test_budget_passed_to_launchd_and_bad_budget_rejected(self):
        import plistlib
        from clash_verge_monitor.service import build_launchd_plist
        args = ("case", "python", "/tmp", "ledger", "auto", 1, "/dev/null", "/dev/null")
        plist = plistlib.loads(build_launchd_plist(*args, raw_budget_mib=2048))
        argv = plist["ProgramArguments"]
        self.assertEqual(argv[argv.index("--raw-budget-mib")+1], "2048")
        with self.assertRaises(ValueError):
            build_launchd_plist(*args, raw_budget_mib=-1)

    def test_accounting_page_and_api_are_read_only_on_older_v2(self):
        from clash_verge_monitor.overview import render_accounting
        store = LedgerStore(self.path)
        with closing(store.connect()) as db, db:
            db.execute("DROP TABLE storage_days")
            db.execute("DROP TABLE ownership_daily")
        before = self.path.read_bytes()
        old = LedgerStore(self.path, read_only=True)
        report = query_response("accounting", old, start=self.day, end=self.day)
        self.assertIsNone(report["data"]["unknown_ratio"])
        self.assertIsNone(report["data"]["meter"]["difference_bytes"])
        self.assertIn("暂无记录",render_accounting(old, self.day, self.day, True))
        self.assertEqual(self.path.read_bytes(),before)

    def test_growth_and_budget_recovery(self):
        store = LedgerStore(self.path, raw_budget_bytes=1)
        item = replace(snapshot("one", 22, 90), started_at=self.now)
        store.record_deltas(DeltaComputer().compute([item], self.now, since=self.now))
        newer = LedgerStore(self.path, raw_budget_bytes=1024**3)
        tomorrow = self.now + timedelta(days=1)
        newer.record_deltas(DeltaComputer().compute([replace(item, started_at=tomorrow)],tomorrow,since=tomorrow))
        report = newer.accounting(self.day, tomorrow.date().isoformat())
        self.assertIsNotNone(report["storage"]["average_daily_growth_bytes"])
        self.assertFalse(report["storage"]["detail_over_budget"])
        self.assertEqual(report["summary_only_bytes"],112)
        self.assertEqual(newer.raw_delta_count(),1)

    def test_breakdown_is_explicit(self):
        store = LedgerStore(self.path)
        report = query_response("accounting",store,start=self.day,end=self.day)["data"]
        self.assertNotIn("breakdown",report["storage"])
        result = query_response("accounting",store,start=self.day,end=self.day,breakdown=True)
        detail = result["data"]["storage"]["breakdown"]
        if detail["status"] != "unsupported":
            self.assertGreater(detail["table_and_index_bytes"]["traffic_deltas"],0)

    def test_socket_source_cache_and_reset(self):
        c = DeltaComputer()
        row = replace(snapshot("one", 0, 0, "Local"), owner_source="socket")
        c.compute([row],self.now)
        example = replace(row,upload=17)
        self.assertEqual(c.compute([example],self.now)[0].owner_source,"socket")
        missing = replace(example,process="unknown",upload=21)
        self.assertEqual(c.compute([missing],self.now)[0].owner_source,"cached")
        self.assertFalse(c.compute([replace(missing,upload=1)],self.now))
        self.assertEqual(c.compute([missing],self.now)[0].owner_source,"unknown")

    def test_unknown_at_destination_change_has_no_stale_app(self):
        computer = DeltaComputer()
        computer.compute([snapshot("a", 1, 2)], self.now)
        other = snapshot("a", 100, 200, "unknown", host="different.example")
        self.assertEqual(computer.compute([other], self.now), [])
        row = computer.compute([replace(other, upload=110)], self.now)[0]
        self.assertEqual((row.process, row.upload_bytes), ("unknown", 10))
