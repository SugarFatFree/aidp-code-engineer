#!/usr/bin/env python3
"""无人值守小项回归：执行真实报告取证正则并核对调用模板和兼容忽略说明。"""
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]


class UnattendedEdgeTests(unittest.TestCase):
    def test_run_summary_counts_only_outer_unittest_result(self):
        import shlex
        import sys
        source = (ROOT / '.aidp/scripts/tests/run.sh').read_text()
        prefix, marker, _ = source.partition('\nrun "test_report_schema.py')
        self.assertTrue(marker, '必须运行当前run.sh中的真实汇总函数')
        cases = [
            ('Ran 1 test in 0.1s\nFAILED (failures=1, errors=1)\n'
             'Ran 10 tests in 0.2s\nOK (skipped=2)\n', 0, 'COUNTS:8:0:2'),
            ('Ran 5 tests in 0.1s\nOK (skipped=5)\n'
             'Ran 7 tests in 0.2s\nFAILED (failures=1, errors=2, skipped=1)\n', 1, 'COUNTS:3:3:1'),
            ('Ran 2 tests in 0.1s\nOK (skipped=2)\n'
             'Ran 3 tests in 0.2s\nOK\n', 0, 'COUNTS:3:0:0'),
            ('Ran 1 test in 0.1s\nOK\nRan 3 tests in 0.2s\n', 1, 'COUNTS:0:0:0'),
        ]
        for output, code, expected in cases:
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                runner = root / '.aidp/scripts/tests/run.sh'
                runner.parent.mkdir(parents=True)
                fixture = root / 'fixture.py'
                fixture.write_text('import sys\nsys.stdout.write(' + repr(output) + ')\nsys.exit(' + str(code) + ')\n')
                runner.write_text(prefix + '\nrun fixture ' + shlex.quote(sys.executable) + ' ' + shlex.quote(str(fixture)) +
                                  '\ndrain\nprintf "COUNTS:%s:%s:%s\\n" "$total_pass" "$total_fail" "$total_skip"\n')
                # 固定串行：调用方环境若带 RUN_JOBS 会改变 fixture 的收尾路径，
                # 但本用例断言的是「串行汇总口径」本身。
                env = {k: v for k, v in os.environ.items() if k != 'RUN_JOBS'}
                result = subprocess.run(['bash', str(runner)], capture_output=True, text=True, env=env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(expected, result.stdout)
                # 同一份汇总函数在并行模式下必须给出相同计数（输出顺序按登记顺序）。
                env['RUN_JOBS'] = '3'
                parallel = subprocess.run(['bash', str(runner)], capture_output=True, text=True, env=env)
                self.assertEqual(parallel.returncode, 0, parallel.stderr)
                self.assertIn(expected, parallel.stdout)

    def test_chain_guard_understands_quoted_context_without_trusting_quoted_flags(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('chain_guard', ROOT / '.aidp/scripts/check_chain_unattended.py')
        guard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guard)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            commands = root / '.aidp/commands'
            commands.mkdir(parents=True)
            (commands / 'sprint-dev.md').write_text('参数 --unattended\n')
            caller = commands / 'sprint-full.md'
            for args, missing in [
                ('--execution-context "$CTX" {NNN} [--from-batch] [--unattended]', False),
                ('{NNN} --execution-context "path with spaces" --unattended', False),
                ('{NNN} --execution-context "$CTX" [--unattended]（其它描述）', False),
                ('{NNN} --execution-context "$CTX" --scale={档位} [--unattended]', False),
                ('{NNN} --execution-context "$CTX" --param=--unattended', True),
                ('{NNN} --execution-context "$CTX"', True),
                ('{NNN} --description "--unattended"', True),
                ('{NNN} --execution-context "$CTX"（务必带 --unattended）', True),
            ]:
                with self.subTest(args=args):
                    caller.write_text('执行：/sprint-dev ' + args + '\n')
                    self.assertEqual(bool(guard.collect(root)), missing)

    def test_report_source_check_understands_emitted_json(self):
        text = (ROOT / '.aidp/flows/sprint-aiauto-test/phase-3-2.md').read_text()
        match = re.search(r"<<'REPORT_READY'\n(.*?)\nREPORT_READY", text, re.S)
        self.assertIsNotNone(match, '报告来源校验必须有真实可执行入口')
        block = match.group(1).replace('{{AIDP_HOME}}', str(ROOT / '.aidp'))
        for payload, invalid in (({'renderMode': 'headless'}, True),
                                 ({'renderMode': 'headed', 'renderModeSource': 'env-facts'}, False),
                                 ({'renderMode': None}, False)):
            import json
            with self.subTest(payload=payload), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / 'build.js'
                path.write_text('window.__BUILDS__.push(' + json.dumps(payload) + ');')
                import sys
                result = subprocess.run([sys.executable, '-c', block, str(path)],
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode != 0, invalid, result.stdout + result.stderr)
                if invalid:
                    self.assertIn('renderMode 缺运行取证来源', result.stderr)
                else:
                    self.assertIn('报告已按真实终态汇总', result.stdout)

    def test_python_failure_callers_are_checked_without_comment_exemptions(self):
        import importlib.util
        import shutil
        spec = importlib.util.spec_from_file_location('freeze_guard', ROOT / '.aidp/scripts/check_freeze_contract.py')
        guard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guard)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            enum = root / '.aidp/flows/sprint-aiauto-test/rationale.md'
            enum.parent.mkdir(parents=True)
            shutil.copy2(ROOT / '.aidp/flows/sprint-aiauto-test/rationale.md', enum)
            scripts = root / '.aidp/scripts'
            scripts.mkdir(parents=True)
            shutil.copy2(ROOT / '.aidp/scripts/autopilot_unfreeze.py', scripts / 'autopilot_unfreeze.py')
            probe = scripts / 'consumer.py'
            probe.write_text("call('autopilot_fail_handle.py', '--freeze-now', '--reason', 'cicd-unreachable')\n")
            result = guard.run(str(root))
            self.assertFalse(any(f['level'] == 'ERROR' for f in result['findings']))
            self.assertFalse(any('`cicd-unreachable` 零写入者' in f['detail'] for f in result['findings']))
            for fragment in ("'--reason', 'unknown-freeze'", "'--reason', reason", "'--reason', 'cicd-unreachable', '--no-card'"):
                probe.write_text("call('autopilot_fail_handle.py', " + fragment + ")\n")
                self.assertTrue(any(f['level'] == 'ERROR' for f in guard.run(str(root))['findings']), fragment)
            probe.write_text("# call('autopilot_fail_handle.py', '--reason', 'cicd-unreachable')\n")
            self.assertTrue(any('`cicd-unreachable` 零写入者' in f['detail'] for f in guard.run(str(root))['findings']))

    def test_python_streak_writer_scan_requires_real_call_or_preflight_bump(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('flowvar_guard', ROOT / '.aidp/scripts/check_flow_var_refs.py')
        guard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guard)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            scripts = root / '.aidp/scripts'
            scripts.mkdir(parents=True)
            consumer = scripts / 'consumer.py'
            consumer.write_text("# call('autopilot_fail_handle.py', '--streak-key', 'cicd_test_streak')\n")
            self.assertEqual(guard._python_streak_writers(str(root)), set())
            consumer.write_text("call('autopilot_fail_handle.py', '--streak-key', 'cicd_test_streak')\n")
            self.assertEqual(guard._python_streak_writers(str(root)), {'cicd_test_streak'})
            handler = scripts / 'autopilot_fail_handle.py'
            constants = "PREFLIGHT_KEYS = {'autopilot': ('preflight_test_streak', 'frozen', 'reason')}\n"
            handler.write_text(constants)
            self.assertNotIn('preflight_test_streak', guard._python_streak_writers(str(root)))
            handler.write_text(constants + "def _preflight(a):\n _be(['bump', k_streak])\n")
            self.assertIn('preflight_test_streak', guard._python_streak_writers(str(root)))

    def test_jq_program_variables_are_not_reported_as_unassigned_shell_variables(self):
        """jq 的 --arg/--argjson 与 `as $x` 是 jq 程序内部变量，不是 shell 变量，不能报“从未赋值”。"""
        import importlib.util
        spec = importlib.util.spec_from_file_location('flowvar_guard', ROOT / '.aidp/scripts/check_flow_var_refs.py')
        guard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guard)
        def refs(text):
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                flow = root / '.aidp/flows/demo'
                flow.mkdir(parents=True)
                (flow / 'phase-1.md').write_text(text)
                result = guard.run(str(root), strict=True)
                return sorted({f['var'] for f in result['findings']})
        declared = ("```bash\nJ='{}'\nPEND='[]'\n"
                    "OUT=$(echo \"$J\" | jq -r --arg who \"$USER\" --argjson p \"$PEND\" "
                    "'[.d[]? | select(.n==$who and (.c as $c | $p | index($c) != null))]')\n```\n")
        self.assertEqual(refs(declared), [])
        undeclared = declared.replace("--arg who \"$USER\" ", "")
        self.assertIn('who', refs(undeclared))

    def test_actual_dev_templates_carry_required_cases_flag(self):
        flow = ROOT / '.aidp/flows/sprint-autopilot'
        for name, command in (('phase-3-5.md', '/sprint-full ${SPRINT_NO}'),
                              ('phase-3-5b.md', '/sprint-batch')):
            text = (flow / name).read_text()
            call = next(line for line in text.splitlines() if command in line and '[--aiauto-test-required]' in line)
            self.assertIn('[--aiauto-test-required]', call)
            self.assertIn('--execution-context', call)
            if name == 'phase-3-5b.md':
                self.assertIn('--skip-context-check', call)
            self.assertIn('SKIP_AIAUTO_TEST!=1', text)

    def test_dirty_tree_default_does_not_stage_everything(self):
        text = (ROOT / '.aidp/flows/sprint-autopilot/phase-0-7.md').read_text()
        row = next(line for line in text.splitlines() if '| 脏树处置' in line)
        self.assertNotIn('git add -A', row)
        self.assertIn('autostash', row)
        self.assertIn('dirty-tree', row)

    def test_legacy_preflight_unfreezes_but_cannot_be_new_freeze_reason(self):
        import json
        import shutil
        import sys
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            scripts = root / '.aidp/scripts'
            shutil.copytree(ROOT / '.aidp/scripts', scripts, ignore=shutil.ignore_patterns('tests', '__pycache__'))
            (root / 'memory').mkdir()
            baseline = root / 'memory/.sprint-autopilot-baseline.json'
            baseline.write_text(json.dumps({'preflight_fail_reason': 'preflight-gate',
                'preflight_frozen_at': '2026-01-01', 'preflight_fail_streak': 3,
                'aiauto_blocked_reason': 'frozen:preflight-incomplete@V1.0.0',
                'versions': {'V1.0.0': {'needs_human': True, 'freeze_reason': 'preflight-incomplete',
                                      'aiauto_frozen_at': '2026-01-01'}}}))
            result = subprocess.run([sys.executable, str(ROOT / '.aidp/scripts/autopilot_fail_handle.py'),
                '--baseline', str(baseline), '--version', 'V1.0.0', '--phase', 'probe',
                '--reason', 'preflight-incomplete', '--why', 'test', '--json'], capture_output=True, text=True)
            self.assertEqual(2, result.returncode)
            result = subprocess.run([sys.executable, str(ROOT / '.aidp/scripts/autopilot_unfreeze.py'),
                'preflight-gate', '--root', str(root), '--json'], capture_output=True, text=True)
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertTrue(json.loads(result.stdout)['cleared'])
            data = json.loads(baseline.read_text())
            self.assertNotIn('aiauto_blocked_reason', data)
            self.assertNotIn('needs_human', data['versions']['V1.0.0'])

    def test_frontend_change_evidence_covers_build_and_fails_closed(self):
        import textwrap
        flow = (ROOT / '.aidp/flows/sprint-autopilot/phase-3-8.md').read_text()
        section = flow.split('BUILD_BASE_COMMIT=', 1)[1].split('$BEB set status', 1)[0]
        script = textwrap.dedent(section[section.index('   VCS_MODE='):])
        script = script.replace('{{AIDP_HOME}}', str(ROOT / '.aidp'))
        script += '\nprintf "FRONTEND=%s\\n" "$FE_CHANGED"\n'
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            def git(*args):
                result = subprocess.run(['git', '-C', str(root), *args],
                                        capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)
                return result.stdout.strip()
            git('init', '-q')
            def commit(name, content):
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding='utf-8')
                git('add', '--', name)
                git('-c', 'user.name=test', '-c', 'user.email=test@example.com',
                    'commit', '-qm', name)
                return git('rev-parse', 'HEAD')
            base = commit('README.md', 'base')
            frontend = commit('code/frontend/页面 名称.js', 'changed')
            head = commit('code/backend/main.py', 'changed')
            for ref, changed, mode in (('', True, 'full'), ('missing-ref', True, 'full'),
                                       (base, True, 'full'), (frontend, False, 'full'), (head, False, 'full'),
                                       ('', False, 'test-only'), (base, False, 'test-only')):
                with self.subTest(ref=ref, mode=mode):
                    result = subprocess.run(['bash', '-c', script], cwd=root,
                        env={**os.environ, 'BUILD_BASE_COMMIT': ref, 'ENTRY_MODE': mode},
                        capture_output=True, text=True, timeout=15)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertIn('FRONTEND=' + str(changed).lower(), result.stdout)
                    if mode != 'test-only' and ref in ('', 'missing-ref'):
                        self.assertIn('保守', result.stderr)

    def test_trimmed_flow_fragments_leave_editing_headroom(self):
        for rel in ('sprint-autopilot/phase-3-8.md', 'version/release-6.md'):
            self.assertLess((ROOT / '.aidp/flows' / rel).stat().st_size, 20200)

    def test_no_flow_fragment_is_within_100_bytes_of_the_hard_limit(self):
        """分片贴着 20480B 硬上限时，任何一行增补都会越界；须在余量耗尽前先二次切分或压缩。"""
        exempt = {'invariants.md', 'usage-guard.md', 'rationale.md', 'output-examples.md', 'README.md'}
        tight = sorted(f'{path.relative_to(ROOT / ".aidp/flows")} 余{20480 - path.stat().st_size}B'
                       for path in (ROOT / '.aidp/flows').rglob('*.md')
                       if path.name not in exempt and 20480 - path.stat().st_size < 100)
        self.assertEqual(tight, [], '分片余量不足 100B，先切分/压缩再改：' + '、'.join(tight))

    def test_old_gitignore_locations_are_labelled_as_legacy(self):
        text = (ROOT / 'skills/aidp-code-engineer/sources/root/gitignore.tpl').read_text()
        for filename in ('memory/.autopilot-ceremony-ledger.json', 'memory/.autopilot-stop-guard-count',
                         'memory/.autopilot-stop-guard-skips.jsonl'):
            lines = text.splitlines()
            n = lines.index(filename)
            context = '\n'.join(lines[max(0, n-3):n])
            self.assertIn('旧版', context)
            self.assertIn('memory/.aidp/', context)


if __name__ == '__main__':
    unittest.main()
