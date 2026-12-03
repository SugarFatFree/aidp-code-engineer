#!/usr/bin/env python3
"""真实 Stop hook 重入：每条阻止路径都有上限并留下可见告警。"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

HOOK = Path(__file__).resolve().parents[2] / 'hooks/autopilot-stop-guard.py'


class StopGuardLimitTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='aidp-stop-limit-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / 'memory').mkdir()
        self.baseline = self.root / 'memory/.sprint-autopilot-baseline.json'
        self.data = {'versions': {'V1': {'run_state': {'next_phase': '3.1-plan'}}}}
        self.save()

    def save(self):
        self.baseline.write_text(json.dumps(self.data), encoding='utf-8')

    def stop(self, session='same-task'):
        env = dict(os.environ, CLAUDE_PROJECT_DIR=str(self.root), AIDP_TICK_COMMAND='sprint-autopilot')
        return subprocess.run([sys.executable, str(HOOK)], input=json.dumps({'session_id': session}),
                              text=True, capture_output=True, env=env, timeout=20)

    def records(self):
        path = self.root / 'memory/.aidp/stop-guard-skips.jsonl'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def test_missing_build_blocks_three_times_then_allows_and_notes_once(self):
        results = [self.stop() for _ in range(6)]
        self.assertEqual([2, 2, 2, 0, 0, 0], [r.returncode for r in results])
        noted = [r for r in self.records() if r['branch'] == 'max-blocks-reached']
        self.assertEqual(1, len(noted))
        self.assertIn('no-build', noted[0]['detail'])
        self.assertIn('上限', results[3].stderr)
        self.assertEqual(2, len([r for r in self.records() if r['branch'] == 'max-blocks-exceeded']),
                         '超上限之后的放行也必须记账（B-11），不能静默')
        self.assertEqual(2, self.stop('new-task').returncode)

    def install_gate(self):
        script = self.root / '.aidp/scripts/autopilot-ceremony-gate.py'
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text('import sys\nfrom pathlib import Path\n'
                          'if sys.argv[1] == "test-loop-alive": print("0")\n'
                          'elif sys.argv[1] == "handback-check" and not Path("ok").exists():\n'
                          ' print("未完成交接"); raise SystemExit(1)\n', encoding='utf-8')
        self.data['versions']['V1'].update(current_build='b1', builds=[{'build': 'b1', 'status': 'open'}])
        self.save()

    def test_handback_has_limit_and_success_clears_build_counter(self):
        self.install_gate()
        results = [self.stop() for _ in range(5)]
        self.assertEqual([2, 2, 2, 0, 0], [r.returncode for r in results])
        self.assertEqual(1, len([r for r in self.records() if r['branch'] == 'max-blocks-reached']))
        # 脚本通过绝对根控制状态，不依赖 hook 子进程 cwd。
        gate = self.root / '.aidp/scripts/autopilot-ceremony-gate.py'
        gate.write_text('import sys\nprint("0" if sys.argv[1] == "test-loop-alive" else "PASS")\n')
        self.assertEqual(0, self.stop().returncode)
        self.install_gate()
        self.assertEqual(2, self.stop().returncode)


    def test_dsh_official_stop_payload_degrades_for_direct_calls_and_keeps_os_tick(self):
        """DSH 官方 Stop 载荷 transcript_path 恒为空串：直接调用的 autopilot 轮次无可信识别 → 明确降级放行（不误拦）；
        OS tick 经 AIDP_TICK_COMMAND 注入时仍按收尾门拦截。"""
        self.install_gate()
        payload = {'session_id': 'dsh-direct', 'transcript_path': '', 'hook_event_name': 'Stop',
                   'stop_hook_active': False, 'cwd': str(self.root)}
        base = {k: v for k, v in os.environ.items() if k != 'AIDP_TICK_COMMAND'}
        direct = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(payload), text=True,
                                capture_output=True, env=dict(base, CLAUDE_PROJECT_DIR=str(self.root)), timeout=20)
        self.assertEqual(0, direct.returncode, direct.stdout + direct.stderr)
        self.assertNotIn('decision', direct.stdout)
        tick = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(payload), text=True,
                              capture_output=True, env=dict(base, CLAUDE_PROJECT_DIR=str(self.root),
                                                            AIDP_TICK_COMMAND='sprint-autopilot'), timeout=20)
        self.assertEqual(2, tick.returncode, tick.stdout + tick.stderr)


if __name__ == '__main__':
    unittest.main()
