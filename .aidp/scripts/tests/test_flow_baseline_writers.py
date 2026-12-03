#!/usr/bin/env python3
"""交接字段守卫识别真实 Python 子进程写入，不把注释或无关 argv 当生产者。"""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from check_flow_var_refs import _scan_baseline_fields


class PythonBaselineWritersTest(unittest.TestCase):
    def fields(self, text):
        with tempfile.TemporaryDirectory() as td:
            scripts = Path(td) / '.aidp/scripts'
            scripts.mkdir(parents=True)
            (scripts / 'writer.py').write_text(text, encoding='utf-8')
            return _scan_baseline_fields(td)[1]

    def test_subprocess_argv_with_join_and_dynamic_pairs(self):
        fields = self.fields('''import subprocess, os
subprocess.run([sys.executable, os.path.join(HERE, "baseline_edit.py"),
    "--version", version, "set", *status_fields,
    "ai_report_finalized", "true", "finished_at", stamp])
''')
        self.assertIn('ai_report_finalized', fields)
        self.assertIn('finished_at', fields)
        self.assertNotIn('true', fields)

    def test_comment_and_other_program_are_not_writers(self):
        fields = self.fields('''# subprocess.run(["baseline_edit.py", "set", "ai_report_finalized", "true"])
subprocess.run(["other.py", "set", "ai_report_finalized", "true"])
example = ["baseline_edit.py", "set", "ai_report_finalized", "true"]
''')
        self.assertNotIn('ai_report_finalized', fields)


if __name__ == '__main__':
    unittest.main()
