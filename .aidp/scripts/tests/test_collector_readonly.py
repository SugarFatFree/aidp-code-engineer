#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""check_collector_readonly.py：基线采集器只读断言（静态）回归。"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
CHECK = SCRIPTS / "check_collector_readonly.py"
sys.path.insert(0, str(SCRIPTS))
import check_collector_readonly as C  # noqa: E402

CLEAN_PY = '''\
import os, requests
def mask(v):
    return "***"
def collect(cur):
    cur.execute("SELECT TABLE_NAME FROM USER_TABLES")
    cur.execute("select column_name, comments from all_col_comments where table_name = :t", {"t": "T"})
    last_update = cur.fetchone()          # 变量名含 update 不是写语句
    return requests.get(os.environ["NACOS_URL"] + "/nacos/v1/cs/configs", timeout=10)
'''


class CollectorReadonlyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "scripts/baseline").mkdir(parents=True)

    def put(self, name, text):
        (self.root / "scripts/baseline" / name).write_text(text, encoding="utf-8")

    def run_cli(self, *args):
        cp = subprocess.run([sys.executable, str(CHECK), "--root", str(self.root), "--json", *args],
                            capture_output=True, text=True)
        return cp.returncode, json.loads(cp.stdout or "{}")

    def test_clean_read_only_collector_passes(self):
        self.put("collect.py", CLEAN_PY)
        code, out = self.run_cli()
        self.assertEqual(code, 0, out)
        self.assertTrue(out["ok"])
        self.assertEqual(out["violations"], [])
        self.assertGreaterEqual(out["read_evidence"], 2)
        self.assertEqual(out["warnings"], [])

    def test_database_write_statements_are_violations(self):
        cases = {
            "a.py": 'cur.execute("DELETE FROM T_LOCK WHERE ID = 1")',
            "b.java": 'stmt.execute("INSERT INTO T_X VALUES (1)");',
            "c.py": 'cur.execute("update T_X set A = 1")',
            "d.py": 'cur.execute("""CREATE TABLE T_Y (ID INT)""")',
            "e.py": 'cur.execute("ALTER TABLE T_Y ADD COLUMN C INT")',
            "f.py": 'cur.execute("DROP TABLE T_Y")',
            "g.py": 'cur.execute("TRUNCATE TABLE T_Y")',
            "h.py": 'cur.execute("BEGIN EXECUTE IMMEDIATE \'x\'; END;")',
            "i.py": 'cur.execute("SELECT ID FROM T_LOCK WHERE ID = 1 FOR UPDATE")',
            "j.py": 'cur.execute("GRANT SELECT ON T_X TO bob")',
            "k.py": 'cur.execute("MERGE INTO T_X USING DUAL ON (1=1)")',
            "l.py": 'cur.execute("CALL refresh_stats()")',
        }
        for name, text in cases.items():
            self.put(name, text + "\n")
        code, out = self.run_cli()
        self.assertEqual(code, 1)
        flagged = {Path(v["file"]).name for v in out["violations"]}
        self.assertEqual(flagged, set(cases), out["violations"])

    def test_http_write_requests_are_violations(self):
        cases = {
            "a.py": 'requests.post(url, json=body)',
            "b.py": 'session.delete(url)',
            "c.mjs": 'await fetch(url, { method: "PUT", body })',
            "d.sh": 'curl -X POST "$NACOS/nacos/v1/cs/configs" -d "dataId=x"',
            "e.sh": 'curl -s --data "a=b" "$URL"',
            "f.java": 'HttpPost post = new HttpPost(url);',
            "g.java": 'configService.publishConfig(dataId, group, content);',
            "h.py": 'httpx.patch(url)',
        }
        for name, text in cases.items():
            self.put(name, text + "\n")
        code, out = self.run_cli()
        self.assertEqual(code, 1)
        self.assertEqual({Path(v["file"]).name for v in out["violations"]}, set(cases), out["violations"])

    def test_comments_and_unrelated_words_are_not_violations(self):
        self.put("collect.py", CLEAN_PY + '# DELETE FROM x ; requests.post(url)\n"""\n'
                 "x\n")  # 末尾孤立 docstring 开头不影响
        self.put("q.sql", "-- DROP TABLE T;\n/* INSERT INTO T VALUES (1)\n   DELETE FROM T */\nSELECT UPDATE_TIME, CREATE_TIME "
                 "FROM information_schema.TABLES;\n")
        code, out = self.run_cli()
        self.assertEqual(code, 0, out["violations"])

    def test_hardcoded_secret_and_missing_mask_are_warnings_not_failures(self):
        self.put("collect.py", 'import requests\npassword = "Sup3rSecret99"\nrequests.get("http://x/y")\n'
                               'cur.execute("SELECT 1 FROM DUAL")\n')
        code, out = self.run_cli()
        self.assertEqual(code, 0)
        kinds = " | ".join(w["kind"] for w in out["warnings"])
        self.assertIn("硬编码口令", kinds)
        self.assertIn("打码", kinds)
        self.assertNotIn("Sup3rSecret99", json.dumps(out, ensure_ascii=False), "输出不得回显口令明文")

    def test_evidence_masks_each_secret_but_keeps_identifying_ends(self):
        self.put("collect.py", 'requests.post("https://host/?token=abcdefghij", password="S3cretPw", api_key="othersecret")\n')
        code, out = self.run_cli()
        self.assertEqual(code, 1)
        evidence = out["violations"][0]["text"]
        for raw in ("abcdefghij", "S3cretPw", "othersecret"):
            self.assertNotIn(raw, evidence)
        for preview in ("abc****hij", "S3c****tPw", "oth****ret"):
            self.assertIn(preview, evidence)
        self.assertEqual(C._mask(evidence), evidence)

    def test_env_driven_credentials_do_not_warn(self):
        self.put("collect.py", 'import os\npassword = os.environ["DB_PWD"]\nmask = lambda s: "***"\n'
                               'cur.execute("SELECT 1 FROM DUAL")\n')
        code, out = self.run_cli()
        self.assertEqual((code, out["warnings"]), (0, []))

    def test_missing_directory_and_explicit_files(self):
        code, out = self.run_cli("--dir", "no/such")
        self.assertEqual(code, 2)
        self.assertIn("不存在", out["error"])
        self.put("ok.py", CLEAN_PY)
        self.put("bad.py", 'cur.execute("DELETE FROM T")\n')
        code, out = self.run_cli("scripts/baseline/ok.py")
        self.assertEqual(code, 0)
        code, out = self.run_cli("scripts/baseline/bad.py")
        self.assertEqual(code, 1)
        self.assertEqual(out["violations"][0]["line"], 1)

    def test_out_directory_reports_are_not_scanned(self):
        self.put("collect.py", CLEAN_PY)
        (self.root / "scripts/baseline/out").mkdir()
        (self.root / "scripts/baseline/out/report.sql").write_text("DELETE FROM T;\n", encoding="utf-8")
        code, out = self.run_cli()
        self.assertEqual(code, 0, out["violations"])

    def test_reference_spec_points_at_this_gate(self):
        spec = (SCRIPTS.parent / "reference/基线采集器生成规约.md").read_text(encoding="utf-8")
        self.assertIn("check_collector_readonly.py", spec)
        for phrase in ("全程只读", "SELECT", "GET", "打码", "只读断言", "scripts/baseline/", "脚本值 vs 库内真实值",
                       "project.sql_dialect", "必须存在的行"):
            self.assertIn(phrase, spec)


if __name__ == "__main__":
    unittest.main()
