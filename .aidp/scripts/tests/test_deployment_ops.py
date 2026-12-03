#!/usr/bin/env python3
"""离线真实子进程：SQL 台账渲染/内容核对与 batch 消费者；不连接数据库。"""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "deployment_ops.py"


class DeploymentOpsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "memory").mkdir()

    def run_cli(self, *args):
        result = subprocess.run([sys.executable, "-I", str(SCRIPT), "--root", str(self.root), *args],
                                capture_output=True, text=True)
        return result.returncode, (json.loads(result.stdout) if result.stdout.strip() else {}), result.stderr

    def test_removed_subcommands_are_rejected_and_touch_nothing(self):
        for args in (("backup", "--kind", "database", "--target", "dev/db"),
                     ("note", "--version", "V1", "--ref", "code/migrate.sql"),
                     ("pending", "--version", "V1")):
            rc, _out, err = self.run_cli(*args)
            self.assertEqual(rc, 2, args)
            self.assertIn("invalid choice", err)
        self.assertFalse((self.root / "memory/.sprint-autopilot-baseline.json").exists())
        self.assertFalse(list(self.root.glob("docs/**/*")))

    def test_daily_phase_removed_and_ledger_never_touches_baseline(self):
        rc, _out, err = self.run_cli("sql-ledger", "--version", "V1", "--phase", "daily", "--input", "x")
        self.assertEqual(rc, 2)
        self.assertIn("invalid choice", err)
        for phase in ("planning", "release"):
            sql = self.root / "docs/deployment/V1/sql/增量/01_change.sql"
            sql.parent.mkdir(parents=True, exist_ok=True)
            sql.write_text("ALTER TABLE item ADD COLUMN label TEXT;")
            source = self.root / "ops.json"
            source.write_text(json.dumps({"upgrade": [{"database": "dev/app", "scripts": [str(sql.relative_to(self.root))]}],
                                         "password": "must-not-render", "test_count": 90, "analysis": "not-ops"}))
            rc, result, _err = self.run_cli("sql-ledger", "--version", "V1", "--phase", phase, "--input", str(source))
            self.assertEqual(rc, 0, result)
            self.assertNotIn("pending_refs", result)
            output = Path(result["path"]).read_text()
            self.assertEqual(output, "# V1 SQL 执行台账\n\n## 手工升级\n\n| 目标数据库 | SQL脚本路径（按执行顺序） |\n|---|---|\n| dev/app | `docs/deployment/V1/sql/增量/01_change.sql` |\n")
        self.assertFalse((self.root / "memory/.sprint-autopilot-baseline.json").exists())

    def test_release_guard_accepts_machine_evidence_without_analysis_in_ops_docs(self):
        import hashlib
        import importlib.util
        spec = importlib.util.spec_from_file_location("release_baseline_fixture", SCRIPT.parent / "release_baseline_check.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        version = self.root / "docs/deployment/V1"
        (version / "sql/全量").mkdir(parents=True)
        (version / "配置文件/全量").mkdir(parents=True)
        (version / "README.md").write_text("全新部署执行全量；升级执行增量，两套不叠加。")
        (version / "sql/全量/建表说明.md").write_text("目标库 app；执行 01_create.sql。")
        (version / "sql/全量/01_create.sql").write_text("CREATE TABLE app_item(id INT);")
        (version / "配置文件/全量/配置说明.md").write_text("导入 app.yml 后启动服务。")
        (version / "配置文件/全量/app.yml").write_text("port: 8000\n")
        records = {}
        for track in ("sql", "配置文件"):
            files = {p.relative_to(version).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                     for p in (version / track / "全量").glob("*") if p.suffix != ".md"}
            records[track] = {"source": "dev/app", "read_method": "metadata-readonly", "excluded": [], "files": files}
        (self.root / "memory/.sprint-autopilot-baseline.json").write_text(json.dumps({"deployment_baseline_checks": {"V1": records}}))
        report = module.Report()
        module.check_structure(version, report)
        self.assertFalse(report.errors, report.errors)
        (version / "sql/全量/01_create.sql").write_text("CREATE TABLE changed(id INT);")
        changed = module.Report()
        module.check_structure(version, changed)
        self.assertTrue(changed.errors)

    def test_sql_applied_requires_current_hash_and_reads_no_database(self):
        import hashlib
        sql = self.root / 'docs/deployment/V1/sql/增量/01_change.sql'
        sql.parent.mkdir(parents=True)
        sql.write_text('ALTER TABLE item ADD COLUMN label TEXT;')
        ledger = self.root / 'memory/V1/alice/.applied-sql.json'
        ledger.parent.mkdir(parents=True)
        sha = hashlib.sha256(sql.read_bytes()).hexdigest()
        for data, expected, rc in (({sql.name: {'sha256': sha, 'applied_at': '2026-12-04'}}, 'verified', 0),
                                   ({sql.name: {'sha256': '0' * 64}}, 'unverified', 1),
                                   ({'note': sql.name}, 'unverified', 1),
                                   ([sql.name], 'unverified', 1)):
            with self.subTest(data=data):
                ledger.write_text(json.dumps(data))
                before = {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
                code, out, err = self.run_cli('sql-applied', '--version', 'V1', '--user', 'alice')
                self.assertEqual(code, rc, err)
                self.assertEqual(out['status'], expected)
                self.assertEqual(before, {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob('*') if p.is_file()})
        ledger.write_text(json.dumps({sql.name: {'sha256': sha}}))
        sql.write_text('ALTER TABLE item ADD COLUMN changed TEXT;')
        self.assertEqual(self.run_cli('sql-applied', '--version', 'V1', '--user', 'alice')[0], 1)

    def test_sql_applied_handles_absence_legacy_rollback_and_bad_input(self):
        rc, out, _ = self.run_cli('sql-applied', '--version', 'V1', '--user', 'alice')
        self.assertEqual((rc, out['status']), (0, 'not-applicable'))
        legacy = self.root / 'code/sql/v1'
        legacy.mkdir(parents=True)
        (legacy / '99_回滚脚本.sql').write_text('DROP TABLE item;')
        self.assertEqual(self.run_cli('sql-applied', '--version', 'V1', '--user', 'alice')[1]['status'], 'not-applicable')
        (legacy / '01_change.sql').write_text('CREATE TABLE item(id INT);')
        rc, out, _ = self.run_cli('sql-applied', '--version', 'V1', '--user', 'alice')
        self.assertEqual((rc, out['status']), (1, 'unverified'))
        self.assertEqual(out['files'][0]['status'], 'missing-record')
        self.assertEqual(self.run_cli('sql-applied', '--version', 'V1', '--user', '../other')[0], 2)
        ledger = self.root / 'memory/V1/alice/.applied-sql.json'
        ledger.parent.mkdir(parents=True)
        ledger.write_text('{bad json')
        self.assertEqual(self.run_cli('sql-applied', '--version', 'V1', '--user', 'alice')[0], 2)

    def test_batch_sql_fence_uses_parent_version_and_real_hash_checker(self):
        import os
        import re
        source = {'kind': 'explicit-command', 'command': '/sprint-batch', 'request_id': 'batch-fixture'}
        context = subprocess.run([sys.executable, '-B', str(SCRIPT.parent / 'entry_context.py'),
            'resolve', '--root', str(self.root), '--entry', 'sprint-batch', '--version', 'V1',
            '--authorization-source', json.dumps(source), '--json'], capture_output=True, text=True, timeout=15)
        self.assertEqual(context.returncode, 0, context.stdout + context.stderr)
        context_path = json.loads(context.stdout)['execution_context']
        (self.root / 'memory/.sprint-autopilot-baseline.json').write_text(json.dumps(
            {'autopilot': {'target_version': 'V9'}, 'versions': {'V9': {}}}))
        sql = self.root / 'docs/deployment/V1/sql/增量/01_change.sql'
        sql.parent.mkdir(parents=True)
        sql.write_text('SELECT 1;')
        ledger = self.root / 'memory/V1/alice/.applied-sql.json'
        ledger.parent.mkdir(parents=True)
        ledger.write_text(json.dumps({sql.name: {'sha256': '0' * 64}}))
        flow = (SCRIPT.parent.parent / 'flows/sprint-batch/step-6.md').read_text()
        block = re.search(r'```bash\n(.*?)\n```', flow, re.S).group(1)
        block = block.replace('{{AIDP_HOME}}', str(SCRIPT.parent.parent))
        result = subprocess.run(['bash', '-c', block], cwd=self.root,
            env=dict(os.environ, EXECUTION_CONTEXT=context_path, AIDP_USER='alice'),
            capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        parsed = json.loads(result.stdout.splitlines()[0])
        self.assertEqual(parsed['status'], 'unverified')
        self.assertEqual(parsed['files'][0]['status'], 'changed')
        self.assertIn('V1/sql/', parsed['files'][0]['path'])
        self.assertIn('WARN', result.stdout)

    def test_automatic_migration_and_no_sql_do_not_generate_manual_steps(self):
        source = self.root / "ops.json"
        for data, expected in (({"automatic": True}, "应用启动时自动迁移，无需重复手工执行。"),
                               ({}, "本版本无须手工执行 SQL。")):
            source.write_text(json.dumps(data))
            rc, result, _err = self.run_cli("sql-ledger", "--version", "V1", "--phase", "release", "--input", str(source))
            self.assertEqual(rc, 0, result)
            self.assertEqual(Path(result["path"]).read_text(), f"# V1 SQL 执行台账\n\n{expected}\n")


if __name__ == "__main__":
    unittest.main()
