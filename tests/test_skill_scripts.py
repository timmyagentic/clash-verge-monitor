import importlib.util
import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from datetime import datetime, timezone
from pathlib import Path

from clash_verge_monitor.models import TrafficDelta
from clash_verge_monitor.store import LedgerStore


ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / ".agents" / "skills" / "clash-verge-monitor"
BOOTSTRAP = SKILL / "scripts" / "bootstrap.py"
AUDITOR = SKILL / "scripts" / "monitor.py"


def run_json(script, *arguments, cwd=ROOT):
    completed = subprocess.run(
        [sys.executable, str(script), *map(str, arguments)],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    try:
        document = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise AssertionError(
            f"script returned invalid JSON\nstdout={completed.stdout}\nstderr={completed.stderr}"
        ) from exc
    return completed, document


def seed_database(path):
    store = LedgerStore(path)
    store.record_deltas(
        [
            TrafficDelta(
                ts=datetime(2026, 7, 19, 12, 0, tzinfo=timezone.utc),
                date="2026-07-19",
                connection_id="test",
                process="TestApp",
                host="test.example",
                destination_ip="1.2.3.4",
                source_ip="127.0.0.1",
                source_port=50000,
                destination_port=443,
                network="tcp",
                connection_type="HTTP",
                chains=["Proxy"],
                rule="MATCH",
                upload_bytes=10,
                download_bytes=20,
            )
        ]
    )


def load_bootstrap_module():
    script_dir = str(BOOTSTRAP.parent)
    sys.path.insert(0, script_dir)
    try:
        spec = importlib.util.spec_from_file_location(
            "traffic_auditor_bootstrap",
            BOOTSTRAP,
        )
        if spec is None or spec.loader is None:
            raise RuntimeError("could not load bootstrap module")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(script_dir)


class BootstrapScriptTests(unittest.TestCase):
    def test_missing_launchctl_status_is_unavailable(self):
        bootstrap = load_bootstrap_module()
        with patch.object(bootstrap.subprocess, "run", side_effect=FileNotFoundError("launchctl")):
            self.assertEqual(bootstrap.launchctl_details("test"),
                             {"state": "unavailable", "plist": None})

    def test_source_modified_includes_untracked_files(self):
        bootstrap = load_bootstrap_module()
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp)
            subprocess.run(["git", "init", "-q"], cwd=source, check=True)

            self.assertFalse(bootstrap.source_modified(source))
            (source / "untracked.py").write_text("value = 1\n", encoding="utf-8")
            self.assertTrue(bootstrap.source_modified(source))

    def test_launchctl_parser_uses_top_level_job_state(self):
        bootstrap = load_bootstrap_module()
        details = bootstrap.parse_launchctl_output(
            """
            path = /tmp/example.plist
            state = running
            coalition = {
                state = active
            }
            """
        )

        self.assertEqual(details["state"], "running")
        self.assertEqual(details["plist"], "/tmp/example.plist")

    def test_install_dry_run_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app_root = root / "Application Support" / "ledger"
            launch_agents = root / "LaunchAgents"

            completed, document = run_json(
                BOOTSTRAP,
                "install",
                "--source",
                ROOT,
                "--app-root",
                app_root,
                "--launch-agents-dir",
                launch_agents,
                "--dry-run",
            )

            self.assertEqual(completed.returncode, 0)
            self.assertTrue(document["data"]["dry_run"])
            self.assertEqual(document["data"]["plan"]["raw_days"], 14)
            self.assertFalse(app_root.exists())
            self.assertFalse(launch_agents.exists())

    def test_install_rejects_invalid_raw_days_before_writing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "ledger"
            proc, result = run_json(BOOTSTRAP, "install", "--source", ROOT,
                                    "--app-root", root, "--launch-agents-dir", Path(tmp) / "agents",
                                    "--raw-days", "0")
            self.assertNotEqual(proc.returncode, 0)
            self.assertFalse(result["ok"])
            self.assertFalse(root.exists())

    def test_install_is_idempotent_and_copied_skill_uses_stable_runtime(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app_root = root / "Application Support" / "ledger"
            launch_agents = root / "LaunchAgents"
            database = root / "existing" / "ledger.sqlite"
            secret_file = root / "controller.secret"
            database.parent.mkdir(parents=True)
            seed_database(database)
            secret_file.write_text("super-secret\n", encoding="utf-8")
            secret_file.chmod(0o600)
            arguments = [
                "install",
                "--source",
                ROOT,
                "--app-root",
                app_root,
                "--launch-agents-dir",
                launch_agents,
                "--database",
                database,
                "--secret-file",
                secret_file,
                "--bootstrap-python",
                sys.executable,
            ]

            first, first_document = run_json(BOOTSTRAP, *arguments, "--raw-budget-mib", "1024", "--raw-days", "22")
            second, second_document = run_json(BOOTSTRAP, *arguments)

            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertEqual(second.returncode, 0, second.stderr)
            first_manifest = first_document["data"]["manifest"]
            second_manifest = second_document["data"]["manifest"]
            self.assertEqual(first_manifest["installed_at"], second_manifest["installed_at"])
            self.assertEqual(first_manifest["runtime_python"], second_manifest["runtime_python"])
            runtime_python = Path(second_manifest["runtime_python"])
            self.assertTrue(runtime_python.is_file())
            self.assertEqual(Path(second_manifest["database"]), database.resolve())

            sampler_plist = launch_agents / "com.timmy.clash-verge-monitor.plist"
            plist_bytes = sampler_plist.read_bytes()
            plist = plistlib.loads(plist_bytes)
            self.assertEqual(plist["ProgramArguments"][0], str(runtime_python))
            self.assertNotIn(str(ROOT / ".venv"), plist_bytes.decode("utf-8"))
            self.assertNotIn("super-secret", plist_bytes.decode("utf-8"))
            self.assertIn(str(secret_file.resolve()), plist["ProgramArguments"])
            self.assertEqual(second_manifest["raw_days"], 22)
            argv = plist["ProgramArguments"]
            self.assertEqual(argv[argv.index("--raw-days") + 1], "22")
            self.assertEqual(second_manifest["raw_budget_mib"], 1024)
            self.assertIn("--raw-budget-mib", plist["ProgramArguments"])

            copied_skill = root / "copied-skill"
            shutil.copytree(SKILL, copied_skill)
            completed, audit = run_json(
                copied_skill / "scripts" / "monitor.py",
                "audit",
                "--app-root",
                app_root,
                "--end-date",
                "2026-07-19",
                cwd=root,
            )
            self.assertEqual(completed.returncode, 0, json.dumps(audit, indent=2))
            self.assertEqual(audit["operation"], "audit")
            self.assertEqual(audit["data"]["summary"]["total_bytes"], 30)

            clean_environment = os.environ.copy()
            clean_environment.pop("PYTHONPATH", None)
            clean_environment.pop("PYTHONHOME", None)
            imported = subprocess.run(
                [
                    str(runtime_python),
                    "-c",
                    "import clash_verge_monitor as p; print(p.__file__)",
                ],
                cwd=root,
                capture_output=True,
                text=True,
                env=clean_environment,
                check=True,
            )
            self.assertIn(str(app_root / "runtime"), imported.stdout)

            uninstall, uninstall_document = run_json(
                BOOTSTRAP,
                "uninstall",
                "--app-root",
                app_root,
                "--launch-agents-dir",
                launch_agents,
            )
            self.assertEqual(uninstall.returncode, 0)
            self.assertTrue(uninstall_document["data"]["dry_run"])
            self.assertTrue(runtime_python.is_file())
            self.assertTrue(database.is_file())


if __name__ == "__main__":
    unittest.main()

class RollbackTests(unittest.TestCase):
    def test_rollback_preview_is_read_only_and_schema_guarded(self):
        bootstrap=load_bootstrap_module()
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);app=root/'app';agents=root/'agents';app.mkdir();agents.mkdir()
            db=root/'db.sqlite';seed_database(db)
            manifest={'runtime_python':sys.executable,'database':str(db),'version':'test','database_schema_max':2}
            (app/'install.json').write_text(json.dumps(manifest))
            for label in (bootstrap.SAMPLER_LABEL,bootstrap.WEB_LABEL):
                (agents/f'{label}.plist').write_bytes(plistlib.dumps({'Label':label,'ProgramArguments':[sys.executable,'-m','clash_verge_monitor','run','--database',str(db)]}))
            checkpoint=bootstrap.save_checkpoint(app,agents)
            before=(app/'install.json').read_bytes()
            args=['rollback','--app-root',app,'--launch-agents-dir',agents,'--checkpoint',checkpoint]
            completed,doc=run_json(BOOTSTRAP,*args)
            self.assertEqual(completed.returncode,0,doc)
            self.assertTrue(doc['data']['dry_run'])
            self.assertEqual(before,(app/'install.json').read_bytes())
            completed,doc=run_json(BOOTSTRAP,*args,'--apply')
            self.assertEqual(completed.returncode,0,doc)
            saved=json.loads(checkpoint.read_text());saved['manifest']['database_schema_max']=0
            checkpoint.write_text(json.dumps(saved))
            completed,doc=run_json(BOOTSTRAP,*args)
            self.assertNotEqual(completed.returncode,0)
            self.assertIn('schema',doc['errors'][0]['message'])

class AssetRuntimeTests(unittest.TestCase):
    def test_assets_participate_in_runtime_identity(self):
        bootstrap=load_bootstrap_module()
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);package=root/'src'/'clash_verge_monitor';(package/'assets').mkdir(parents=True)
            (package/'__init__.py').write_text('')
            css=package/'assets'/'dashboard.css';css.write_text('before')
            before=bootstrap.runtime_digest(root);css.write_text('after')
            self.assertNotEqual(before,bootstrap.runtime_digest(root))


class RenameCompatibilityTests(unittest.TestCase):
    def test_old_and_new_module_return_same_capabilities(self):
        documents = []
        for module in ("clash_verge_monitor", "clash_verge_traffic_ledger"):
            result = subprocess.run([sys.executable, "-m", module, "capabilities"],
                                    capture_output=True, text=True, check=True)
            documents.append(json.loads(result.stdout))
        self.assertEqual(documents[0]["data"], documents[1]["data"])
        self.assertEqual(documents[1]["runtime"]["name"], "clash-verge-monitor")

    def test_default_root_keeps_legacy_data_and_rejects_ambiguity(self):
        bootstrap = load_bootstrap_module()
        from lib.paths import default_app_root
        with tempfile.TemporaryDirectory() as tmp, patch("pathlib.Path.home", return_value=Path(tmp)):
            base = Path(tmp) / "Library/Application Support"
            self.assertEqual(default_app_root().name, "clash-verge-monitor")
            old = base / "clash-verge-traffic-ledger"
            old.mkdir(parents=True)
            (old / "data").mkdir()
            self.assertEqual(default_app_root(), old)
            (base / "clash-verge-monitor").mkdir()
            with self.assertRaisesRegex(ValueError, "Both"):
                default_app_root()

    def test_upgrade_keeps_custom_database_and_service_identity(self):
        bootstrap = load_bootstrap_module()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); app = root / "old-app"; agents = root / "agents"
            app.mkdir(); agents.mkdir()
            database = root / "custom-history.sqlite"
            seed_database(database)
            before = database.read_bytes()
            label = "com.timmy.clash-verge-traffic-ledger"
            manifest = {"database": str(database), "runtime_python": sys.executable,
                        "sampler_plist": str(agents / f"{label}.plist"),
                        "installed_at": "previous-install"}
            (app / "install.json").write_text(json.dumps(manifest))
            for name in (label, label + ".web"):
                (agents / f"{name}.plist").write_bytes(plistlib.dumps({
                    "Label": name, "WorkingDirectory": str(app),
                    "ProgramArguments": [sys.executable, "-m", "clash_verge_traffic_ledger"]}))
            for _ in range(2):
                result, doc = run_json(BOOTSTRAP, "install", "--source", ROOT,
                                      "--app-root", app, "--launch-agents-dir", agents)
                self.assertEqual(result.returncode, 0, doc)
                saved = doc["data"]["manifest"]
                self.assertEqual(saved["database"], str(database.resolve()))
                self.assertEqual(saved["installed_at"], "previous-install")
                self.assertEqual(saved["runtime_module"], "clash_verge_monitor")
                self.assertEqual(database.read_bytes(), before)
                self.assertEqual(len(list(agents.glob("*.plist"))), 2)
                plist = plistlib.loads((agents / f"{label}.plist").read_bytes())
                self.assertEqual(plist["ProgramArguments"][2], "clash_verge_monitor")
            result, doc = run_json(AUDITOR, "audit", "--app-root", app, "--end-date", "2026-07-19")
            self.assertEqual(result.returncode, 0, doc)
            self.assertEqual(doc["data"]["summary"]["total_bytes"], 30)
            # Old copied Skills still invoke the legacy module in the upgraded runtime.
            result = subprocess.run([saved["runtime_python"], "-I", "-m",
                                     "clash_verge_traffic_ledger", "capabilities"],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["runtime"]["name"], "clash-verge-monitor")

    def test_duplicate_services_fail_before_writing(self):
        bootstrap = load_bootstrap_module()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); agents = root / "agents"; agents.mkdir()
            for label in ("com.timmy.clash-verge-monitor", "com.timmy.clash-verge-traffic-ledger"):
                (agents / f"{label}.plist").write_bytes(b"existing")
            result, doc = run_json(BOOTSTRAP, "install", "--source", ROOT,
                                  "--app-root", root / "app", "--launch-agents-dir", agents)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse((root / "app").exists())
            self.assertIn("Both", doc["errors"][0]["message"])


class ForeignServiceRenameTests(unittest.TestCase):
    def test_legacy_service_in_another_root_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); agents = root / "agents"; agents.mkdir()
            path = agents / "com.timmy.clash-verge-traffic-ledger.plist"
            original = plistlib.dumps({"WorkingDirectory": str(root / "other")})
            path.write_bytes(original)
            result, doc = run_json(BOOTSTRAP, "install", "--source", ROOT,
                                  "--app-root", root / "new", "--launch-agents-dir", agents)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("another installation", doc["errors"][0]["message"])
            self.assertEqual(path.read_bytes(), original)
            self.assertFalse((root / "new").exists())
