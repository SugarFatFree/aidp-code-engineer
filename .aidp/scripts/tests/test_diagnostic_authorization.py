#!/usr/bin/env python3
"""排障复现授权：入口可达、必要低影响请求不重复设门、现有写集边界不放宽。"""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
HOOK = ROOT / '.aidp/hooks/pretool-guard.py'
REFERENCE = 'diagnostic-reproduction.md'


class DiagnosticAuthorizationTest(unittest.TestCase):
    def test_reproduction_policy_is_reachable_from_all_entry_paths(self):
        for rel in ('.aidp/AIDP-AGENTS.md', '.aidp/reference/light-entry.md',
                    '.aidp/flows/sprint-dev/light-context.md', '.aidp/skills/bugfix/SKILL.md',
                    '.aidp/reference/README.md'):
            with self.subTest(entry=rel):
                self.assertTrue(REFERENCE in (ROOT / rel).read_text(encoding='utf-8'), f'{rel} 缺少排障复现入口')

    def test_policy_separates_task_intent_from_http_method_and_test_grants(self):
        text = (ROOT / '.aidp/reference' / REFERENCE).read_text(encoding='utf-8')
        for rule in ('不重复询问', '实际副作用', 'GET', 'POST', '可逆', 'live-tests',
                     'full-regression', '只分析', '跨域', '敏感', '宿主', '写集'):
            with self.subTest(rule=rule):
                self.assertIn(rule, text)

    def explain(self, command):
        with tempfile.TemporaryDirectory() as td:
            proc = subprocess.run([sys.executable, str(HOOK), '--explain', command, '--root', td, '--cwd', td, '--json'],
                                  capture_output=True, text=True, timeout=30)
            self.assertIn(proc.returncode, (0, 2), proc.stderr)
            return json.loads(proc.stdout)

    def test_read_request_does_not_require_an_extra_entry_grant(self):
        command = 'curl --max-time 15 https://example.invalid/api/status'
        for _ in range(2):
            result = self.explain(command)
            self.assertEqual(result['decision'], 'allow')
            self.assertFalse(result['executed'], '这里只解释，不向外部发请求')

    def test_post_query_is_not_mistaken_for_repository_file_write(self):
        # hook 只证明本地写目标边界，不凭 POST 推导远端业务授权；远端副作用须依规约查明。
        result = self.explain("curl --max-time 15 -X POST -d '{\"id\":\"demo\"}' https://example.invalid/api/query")
        self.assertEqual(result['decision'], 'allow')
        self.assertFalse(result['executed'])

    def test_response_redirect_still_requires_authorized_code_write(self):
        result = self.explain('curl --max-time 15 https://example.invalid/api/status > code/response.json')
        self.assertEqual(result['decision'], 'deny')
        self.assertEqual(result['kind'], 'protocol-incomplete')

    def test_fix_command_does_not_gain_live_or_full_test_permissions(self):
        sys.path.insert(0, str(ROOT / '.aidp/scripts'))
        import execution_policy as policy
        actions = set(policy.command_grants({'kind': 'explicit-command', 'command': '/sprint-bugfix', 'request_id': 'diagnostic-test'}))
        self.assertNotIn('live-tests', actions)
        self.assertNotIn('full-regression', actions)
        self.assertNotIn('deploy', actions)


if __name__ == '__main__':
    unittest.main()
