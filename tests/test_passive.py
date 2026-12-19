from contextlib import redirect_stdout
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Thread
import unittest
from unittest.mock import Mock

from clash_verge_monitor.__main__ import main
from clash_verge_monitor.client import ControllerConfig, MihomoClient
from clash_verge_monitor.health import inspect_health
from clash_verge_monitor.monitor import Sampler
from clash_verge_monitor.store import LedgerStore


class PassiveTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Path(temp.name) / "example.sqlite"
        self.store = LedgerStore(self.db)
        paths = self.paths = []

        class Controller(BaseHTTPRequestHandler):
            def do_GET(self):
                paths.append(self.path)
                payload = json.dumps({"connections": [], "version": "example"}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Controller)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.config = ControllerConfig(f"http://127.0.0.1:{server.server_port}")
        self.args = ["health", "--database", str(self.db), "--no-service-check",
                     "--controller", self.config.controller]

    def cli(self, *flags):
        with redirect_stdout(StringIO()) as output:
            code = main([*self.args, *flags])
        self.assertEqual(code, 0, output.getvalue())
        return json.loads(output.getvalue())

    def test_sampler_only_reads_existing_connections(self):
        sampler = Sampler(MihomoClient(self.config), self.store)
        sampler.sample_once()
        sampler.sample_once()
        self.assertEqual(self.paths, ["/connections", "/connections"])

    def test_health_by_default_uses_heartbeat_and_no_credentials(self):
        self.store.record_sample(datetime.now().astimezone(), [], interval=1)
        probe = Mock(side_effect=AssertionError("unexpected controller call"))
        data, _, _ = inspect_health(self.db, self.config, controller_probe=probe, service_label=None)
        probe.assert_not_called()
        self.assertTrue(data["sampling_ready"])
        self.assertIsNone(data["attribution_ready"])
        for flags in ([], ["--no-controller-check"], ["--secret-file", str(self.db.parent / "missing")]):
            report = self.cli(*flags)
            self.assertFalse(report["query"]["check_controller"])
            self.assertIsNone(report["data"]["controller"]["reachable"])
        self.assertEqual(self.paths, [])
        self.assertTrue(self.cli("--check-controller")["data"]["controller"]["reachable"])
        self.assertEqual(self.paths, ["/version", "/connections"])

    def test_wrapper_requires_explicit_check(self):
        root = Path(__file__).resolve().parents[1]
        script = root / ".agents/skills/clash-verge-monitor/scripts/monitor.py"
        for flags in ([], ["--no-controller-check"], ["--check-controller"]):
            result = subprocess.run([sys.executable, str(script), *self.args, *flags,
                                     "--app-root", str(self.db.parent), "--runtime-source", str(root)],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout)
            live = flags == ["--check-controller"]
            self.assertEqual(json.loads(result.stdout)["data"]["controller"]["checked"], live)
            self.assertEqual(self.paths, ["/version", "/connections"] if live else [])
