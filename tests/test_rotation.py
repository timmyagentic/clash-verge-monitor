from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
import plistlib
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from clash_verge_monitor.__main__ import build_parser
from clash_verge_monitor.maintenance import retention
from clash_verge_monitor.monitor import DeltaComputer, Sampler
from clash_verge_monitor.overview import render_accounting
from clash_verge_monitor.service import build_launchd_plist
from clash_verge_monitor.store import LedgerStore
from test_monitor import snapshot


class IdleClient:
    def connection_snapshots(self, **kwargs):
        return []


class RotationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = LedgerStore(Path(tmp.name) / 'ledger.sqlite')
        self.today = datetime(2026, 1, 5, 0, 0, tzinfo=timezone(timedelta(hours=8)))

    def seed(self, days):
        when = self.today - timedelta(days=days)
        item = replace(snapshot('test', 22, 90), started_at=when)
        rows = DeltaComputer().compute([item], when, since=when,
                                       paths={'Proxy': ('test', '["relay"]')})
        self.store.record_sample(when, rows, interval=1)

    def test_first_idle_sample_midnight_and_restart_preserve_history(self):
        for days in (15, 14, 13):
            self.seed(days)
        historical = ('daily_process', 'daily_host', 'hourly_traffic',
                      'ownership_daily', 'storage_days', 'sample_minutes', 'sampler_events')
        with closing(self.store.connect()) as c:
            before = {name: list(c.execute(f'SELECT * FROM {name}')) for name in historical}
        sampler = Sampler(IdleClient(), self.store)
        sampler.sample_once(self.today)
        self.assertEqual(self.store.raw_delta_count(), 2)
        with closing(self.store.connect()) as c:
            self.assertEqual([r[0] for r in c.execute('SELECT delta_id FROM delta_paths ORDER BY 1')], [2, 3])
            for name in historical:
                current = list(c.execute(f'SELECT * FROM {name}'))
                if name == 'sample_minutes':
                    current = [r for r in current if r['minute'] < '2026-01-05']
                self.assertCountEqual(current, before[name], name)
        sampler.sample_once(self.today + timedelta(days=1))
        self.assertEqual(self.store.raw_delta_count(), 1)
        Sampler(IdleClient(), self.store).sample_once(self.today + timedelta(days=5))
        self.assertEqual(self.store.raw_delta_count(), 0)
        self.assertEqual(self.store.rollup_date_count(), 3)

    def test_custom_policy_bounded_batches_then_no_more_work(self):
        for days in (4, 3, 2, 1):
            self.seed(days)
        sampler = Sampler(IdleClient(), self.store, raw_days=2)
        with patch('clash_verge_monitor.store.RAW_PRUNE_BATCH', 1), patch.object(
                self.store, 'rotate_raw', wraps=self.store.rotate_raw) as rotate:
            for i, expected in enumerate([3, 2, 2, 2]):
                sampler.sample_once(self.today + timedelta(seconds=i))
                self.assertEqual(self.store.raw_delta_count(), expected)
            self.assertEqual(rotate.call_count, 3)
        reader = LedgerStore(self.store.path, read_only=True)
        self.assertEqual(reader.accounting('2026-01-01', '2026-01-05')['storage']['raw_days'], 2)
        self.assertIn('前 2 天', render_accounting(reader, '2026-01-01', '2026-01-05'))
        self.assertEqual(retention(reader, today=self.today.date())['settings']['raw_days'], 2)
        with self.assertRaisesRegex(RuntimeError, 'read-only'):
            reader.rotate_raw(self.today.date(), 2)

    def test_first_sample_keeps_a_live_delta_and_does_not_reset_counters(self):
        self.seed(15)
        client = Mock(spec=IdleClient)
        client.connection_snapshots.side_effect = [
            [snapshot("live", 10, 5)], [snapshot("live", 30, 20)], [snapshot("live", 35, 40)]
        ]
        sampler = Sampler(client, self.store)
        sampler.sample_once(self.today - timedelta(seconds=1))
        self.assertEqual(self.store.raw_delta_count(), 1)
        sampler.sample_once(self.today)
        sampler.sample_once(self.today + timedelta(seconds=1))
        self.assertEqual(self.store.raw_delta_count(), 2)
        self.assertEqual(self.store.daily_total("2026-01-05")["total_bytes"], 60)

    def test_cleanup_failure_is_independent_and_retried(self):
        self.seed(15)
        sampler = Sampler(IdleClient(), self.store)
        with patch.object(self.store, 'rotate_raw', side_effect=sqlite3.OperationalError('busy')) as rotate:
            with self.assertLogs('clash_verge_monitor.monitor', level='WARNING'):
                sampler.sample_once(self.today)
                sampler.sample_once(self.today + timedelta(seconds=1))
            self.assertEqual(rotate.call_count, 1)
        self.assertEqual(self.store.sampling_state()['status'], 'ok')
        self.assertEqual(self.store.raw_delta_count(), 1)
        sampler.sample_once(self.today + timedelta(minutes=2))
        self.assertEqual(self.store.raw_delta_count(), 0)

    def test_no_rotation_on_open_or_failed_sample(self):
        self.seed(45)
        client = Mock(spec=IdleClient)
        client.connection_snapshots.side_effect = TimeoutError
        sampler = Sampler(client, LedgerStore(self.store.path))
        with self.assertRaises(TimeoutError):
            sampler.sample_once(self.today)
        self.assertEqual(self.store.raw_delta_count(), 1)

    def test_cli_and_service_configuration(self):
        parser = build_parser()
        self.assertEqual(parser.parse_args(['run']).raw_days, 14)
        for command in ('run', 'install-service'):
            self.assertEqual(parser.parse_args([command, '--raw-days', '21']).raw_days, 21)
        for value in (0, -1, 3651, True):
            with self.assertRaises(ValueError):
                Sampler(IdleClient(), self.store, raw_days=value)
        plist = build_launchd_plist('test', 'python', '/tmp', 'db', 'auto', 1, 'out', 'err', raw_days=21)
        args = plistlib.loads(plist)['ProgramArguments']
        self.assertEqual(args[args.index('--raw-days') + 1], '21')
