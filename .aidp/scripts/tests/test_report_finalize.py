#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_report_finalize.py — report_finalize.py 统一定稿入口的真实 CLI 回归（临时仓 + 真实 emit-report）。

覆盖：静态收尾 closed 与未收敛终态 unconverged 的报告内冻结事实；baseline 回滚后 emit-report 拒覆写、
重跑续完；`--baseline` 自定义路径确实写入所指文件；非法 `--pass-rate` / `--outcome` 在写任何文件前拒绝；
历史定稿缺冻结标记时不重写报告、不改 baseline。
运行：python3 .aidp/scripts/tests/test_report_finalize.py
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SCRIPTS = REPO / ".aidp/scripts"
TEMPLATES = REPO / ".aidp/templates/reports"
VERSION, BUILD = "V9.9.9", "V9.9.9_build1001"
DATA_REL = Path("docs/reports") / VERSION / "AI执行报告" / "data" / (BUILD + ".js")


def _run(args, cwd):
    return subprocess.run([sys.executable] + [str(a) for a in args], cwd=str(cwd), capture_output=True, text=True)


class FinalizeFixture(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="aidp-finalize-test-")
        self.root = Path(self._tmp.name)
        (self.root / "memory").mkdir()
        self.baseline = self.root / "memory/.sprint-autopilot-baseline.json"
        self.baseline.write_text(json.dumps({"versions": {VERSION: {"builds": [
            {"build": BUILD, "status": "dev_done", "ai_report_finalized": False}]}}}), encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def emit_exec(self, pass_rate):
        payload = {"build": BUILD, "version": VERSION, "buildNo": 1001,
                   "overview": {"statusKind": "pend"}, "steps": [], "features": [],
                   "testSummary": {"total": 2, "pass": 1, "fail": 1, "block": 0, "skip": 0, "na": 0,
                                   "passRate": pass_rate, "coverage": None, "browserTested": True,
                                   "unconverged": True}}
        draft = self.root / "draft.json"
        draft.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return _run([SCRIPTS / "emit-report.py", "--repo-root", self.root, "--templates-root", TEMPLATES,
                     "--kind", "exec", "--version", VERSION, "--build", BUILD, "--data", draft,
                     "--baseline", self.baseline, "--json"], self.root)

    def finalize(self, *extra, baseline=None):
        args = [SCRIPTS / "report_finalize.py", "--version", VERSION, "--build", BUILD, "--kind", "exec",
                "--repo-root", self.root, "--baseline", baseline or self.baseline, *extra]
        return _run(args, self.root)

    def data_bytes(self):
        return (self.root / DATA_REL).read_bytes()

    def frozen_fact(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("er", SCRIPTS / "emit-report.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.report_frozen_fact(str(self.root / "docs/reports"), VERSION, BUILD)

    def build_row(self, path=None):
        data = json.loads((path or self.baseline).read_text(encoding="utf-8"))
        return data["versions"][VERSION]["builds"][0]


class StaticAndUnconvergedTerminals(FinalizeFixture):
    def test_static_closed_writes_frozen_fact_then_baseline(self):
        self.assertEqual(self.emit_exec(None).returncode, 0)
        cp = self.finalize("--pass-rate", "null")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        fact = self.frozen_fact()
        self.assertIsNotNone(fact, "静态终态报告内必须有 frozen 事实")
        self.assertTrue(fact["finalized"])
        row = self.build_row()
        self.assertEqual(row["status"], "closed")
        self.assertIs(row["ai_report_finalized"], True)
        self.assertIsNone(row["pass_rate"], "通过率未知须写 null，不得写 0")

    def test_unconverged_never_marked_closed_and_keeps_real_rate(self):
        self.assertEqual(self.emit_exec(0.5).returncode, 0)
        cp = self.finalize("--outcome", "unconverged", "--pass-rate", "0.5")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertIsNotNone(self.frozen_fact(), "未收敛终态报告内必须有 frozen 事实")
        row = self.build_row()
        self.assertEqual(row["status"], "dev_done", "未收敛冻结保留既有 build 状态，不引入新状态枚举")
        self.assertNotEqual(row["status"], "closed")
        self.assertEqual(row["pass_rate"], 0.5)
        self.assertIs(row["ai_report_finalized"], True)

    def test_unconverged_unknown_rate_is_null_not_zero(self):
        self.assertEqual(self.emit_exec(None).returncode, 0)
        cp = self.finalize("--outcome", "unconverged", "--pass-rate", "null")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertIsNone(self.build_row()["pass_rate"])


class RollbackAndCustomBaseline(FinalizeFixture):
    def test_retry_cannot_change_frozen_outcome_or_rate(self):
        self.assertEqual(self.emit_exec(0.5).returncode, 0)
        self.assertEqual(self.finalize("--outcome", "unconverged", "--pass-rate", "0.5").returncode, 0)
        report_before = self.data_bytes()
        cp = self.finalize("--outcome", "closed", "--pass-rate", "1")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertEqual(self.build_row()["status"], "dev_done")
        self.assertEqual(self.build_row()["pass_rate"], 0.5)
        self.assertEqual(self.data_bytes(), report_before)

    def test_rollback_refuses_overwrite_and_rerun_resumes(self):
        self.assertEqual(self.emit_exec(0.5).returncode, 0)
        self.assertEqual(self.finalize("--outcome", "unconverged", "--pass-rate", "0.5").returncode, 0)
        frozen_bytes = self.data_bytes()
        # 模拟 baseline 回滚成未定稿
        self.baseline.write_text(json.dumps({"versions": {VERSION: {"builds": [
            {"build": BUILD, "status": "dev_done", "ai_report_finalized": False}]}}}), encoding="utf-8")
        cp = self.emit_exec(0.9)
        self.assertEqual(cp.returncode, 2, "报告内冻结事实仍须拦住覆盖（fail-closed）")
        self.assertEqual(self.data_bytes(), frozen_bytes, "被拒写入后报告字节不得改变")
        # 重跑续完：报告不重写，只补 baseline
        cp = self.finalize("--outcome", "unconverged", "--pass-rate", "0.5")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertEqual(self.data_bytes(), frozen_bytes, "重跑不得重写已冻结报告")
        self.assertIs(self.build_row()["ai_report_finalized"], True)

    def test_custom_baseline_path_is_the_one_written(self):
        self.assertEqual(self.emit_exec(None).returncode, 0)
        custom = self.root / "state" / "custom-baseline.json"
        custom.parent.mkdir()
        custom.write_text(self.baseline.read_text(encoding="utf-8"), encoding="utf-8")
        default_before = self.baseline.read_bytes()
        cp = self.finalize("--pass-rate", "null", baseline=custom)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertIs(self.build_row(custom)["ai_report_finalized"], True)
        self.assertEqual(self.baseline.read_bytes(), default_before, "默认 baseline 不得被改动")


class RejectBeforeWrite(FinalizeFixture):
    def test_invalid_pass_rate_rejected_before_any_write(self):
        self.assertEqual(self.emit_exec(0.5).returncode, 0)
        data_before = self.data_bytes()
        base_before = self.baseline.read_bytes()
        for bad in ("abc", '"0.5"', "true", "NaN", "Infinity", "1.5", "-0.1", "[]", "1e999", ""):
            with self.subTest(pass_rate=bad):
                cp = self.finalize("--pass-rate", bad)
                self.assertEqual(cp.returncode, 1, cp.stderr)
                self.assertIn("未写报告", cp.stderr)
                self.assertEqual(self.data_bytes(), data_before)
                self.assertEqual(self.baseline.read_bytes(), base_before)
                self.assertIsNone(self.frozen_fact())

    def test_invalid_outcome_rejected_by_cli_choices(self):
        self.assertEqual(self.emit_exec(0.5).returncode, 0)
        data_before = self.data_bytes()
        cp = self.finalize("--outcome", "closed-ish")
        self.assertEqual(cp.returncode, 2)
        self.assertEqual(self.data_bytes(), data_before)
        self.assertIsNone(self.frozen_fact())

    def test_missing_report_data_refused(self):
        cp = self.finalize("--pass-rate", "null")
        self.assertEqual(cp.returncode, 2, cp.stderr)
        self.assertEqual(self.build_row()["ai_report_finalized"], False)


class LegacyUnmarkedReport(FinalizeFixture):
    def test_finalized_report_without_marker_is_left_intact(self):
        self.assertEqual(self.emit_exec(0.5).returncode, 0)
        # 历史定稿：baseline 已冻结、报告内无 frozen（旧版本写出）
        row = self.build_row()
        row["ai_report_finalized"] = True
        row["status"] = "closed"
        self.baseline.write_text(json.dumps({"versions": {VERSION: {"builds": [row]}}}), encoding="utf-8")
        data_before = self.data_bytes()
        base_before = self.baseline.read_bytes()
        cp = self.finalize("--outcome", "unconverged", "--pass-rate", "0.9")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertTrue(json.loads(cp.stdout)["legacy_unmarked"])
        self.assertEqual(self.data_bytes(), data_before, "历史定稿报告不得被重写")
        self.assertEqual(self.baseline.read_bytes(), base_before, "历史终态不得被改写为 unconverged")


if __name__ == "__main__":
    unittest.main(verbosity=2)
