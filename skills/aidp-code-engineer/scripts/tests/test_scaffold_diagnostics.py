#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""升级通知诊断只读、不清空记忆冲突且从不发送。"""
import json
from unittest import mock
import subprocess
import unittest

import _helpers as H
import scaffold as S
import scaffold_marker
from _scaffold_modes_common import (
    scaffold,
)
class NotificationConfigDiagnosticsTest(unittest.TestCase):
    def test_real_upgrade_diagnostic_does_not_clear_memory_conflict(self):
        with H.TempRepo() as root:
            scaffold(root, "--agent", "claude", "--user", "alice")
            target = root / "AGENTS.md"
            original = target.read_text(encoding="utf-8")
            conflict = original.replace("开发者母语**中文**", "开发者母语**法文**")
            self.assertNotEqual(original, conflict)
            target.write_text(conflict, encoding="utf-8")
            scaffold_marker.write_version(root, "V0.0.1")
            result = scaffold(root, "--mode", "upgrade", "--agent", "claude")
            self.assertTrue(result["pending"])
            self.assertFalse(result["notify_diagnostics"]["delivery_verified"])
            self.assertEqual(target.read_text(encoding="utf-8"), conflict)
            self.assertTrue(result["rewrite_queue"])
            final = H.run_script("finalize_upgrade.py", "--root", root, "--json", check=False)
            self.assertEqual(final.returncode, 1, final.stdout)

    def test_upgrade_notification_diagnostic_is_read_only_and_never_sends(self):
        with H.TempRepo() as root:
            script = root / ".claude/scripts/notify.py"
            script.parent.mkdir(parents=True)
            script.write_text("# diagnostic fixture\n")
            report = S.Report()
            responses = [
                {"ready": False, "status": "unavailable", "reason": "notify.channels 未配置", "channels": [], "delivery_verified": False},
                {"ready": False, "status": "unavailable", "reason": "逐项诊断", "channels": [{"field": "channels[0]", "status": "unavailable", "reason": "command 缺失"}], "repair": "编辑notify.channels", "delivery_verified": False},
                {"ready": True, "status": "ready", "channels": [], "delivery_verified": False},
            ]
            for response in responses:
                with self.subTest(ready=response["ready"], reason=response.get("reason")):
                    with mock.patch.object(S.subprocess, "run", return_value=subprocess.CompletedProcess([], 0 if response["ready"] else 3, json.dumps(response), "")) as runner:
                        actual = S.diagnose_notify_config(root, ".claude", report)
                    argv = runner.call_args.args[0]
                    self.assertIn("--check-config", argv)
                    self.assertNotIn("--auto", argv)
                    self.assertNotIn("--title", argv)
                    self.assertEqual(actual, response)
            self.assertTrue(any("未配置" in note for note in report.notes))
            self.assertTrue(any("不可用" in note for note in report.warnings))
            self.assertTrue(any("未发送" in note for note in report.notes))


if __name__ == "__main__":
    unittest.main()
