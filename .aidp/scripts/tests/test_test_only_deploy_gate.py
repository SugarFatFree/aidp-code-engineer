#!/usr/bin/env python3
"""执行实际 test-only 入口围栏，确认无部署或状态损坏时不能推进。"""
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / '.aidp/scripts/test_only_deploy_gate.py'
FLOW = ROOT / '.aidp/flows/sprint-autopilot/phase-3-2.md'


class TestOnlyDeployGateTest(unittest.TestCase):
    def run_gate(self, data, *, flow=False):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            baseline = root / 'memory/.sprint-autopilot-baseline.json'
            baseline.parent.mkdir()
            baseline.write_text(json.dumps(data), encoding='utf-8')
            if flow:
                text = FLOW.read_text(encoding='utf-8')
                match = re.search(r'(?m)^\s*if \[ "\$ENTRY_MODE" = test-only \]; then\n.*?^\s*fi', text, re.S)
                self.assertIsNotNone(match)
                code = match.group().replace('{{AIDP_HOME}}', str(ROOT / '.aidp'))
                args = ['bash', '-c', 'ENTRY_MODE=test-only\nTARGET_VERSION=V1\n' + code + '\ntouch advanced']
            else:
                args = [sys.executable, str(SCRIPT), '--version', 'V1']
            result = subprocess.run(args, cwd=root, text=True, capture_output=True, timeout=30)
            return result, (root / 'advanced').exists(), baseline.read_text(encoding='utf-8')

    def test_missing_deployment_stops_actual_flow(self):
        data = {'versions': {'V1': {}}}
        result, advanced, after = self.run_gate(data, flow=True)
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertFalse(advanced)
        self.assertEqual(json.loads(after), data)

    def test_malformed_state_stops_actual_flow(self):
        result, advanced, _ = self.run_gate([], flow=True)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertFalse(advanced)

    def test_existing_deployment_continues_actual_flow(self):
        result, advanced, _ = self.run_gate({'versions': {'V1': {'last_deployed_at': '2026-12-01T10:00:00Z'}}}, flow=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(advanced)

    def test_invalid_versions_shape_is_error(self):
        result, _, _ = self.run_gate({'versions': ['V1']})
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(json.loads(result.stdout)['status'], 'ERROR')

    def test_invalid_version_shape_is_error(self):
        result, _, _ = self.run_gate({'versions': {'V1': []}})
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
