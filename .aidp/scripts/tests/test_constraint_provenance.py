#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""B 类回归：逆向生成不得把「代码没做的事」写成「禁止」。

· B1 `check_constraint_provenance.py`：架构约束 / ADR 里的否定式约束句须带来源标记，无来源 → WARN；已带标记、示例块、
  引用说明、代码围栏、非 ADR 段落不误报。
· B4 同一脚本：「应用会 / 不会自动做某事」声称同行须有 `〔来源：代码|测试 …〕`。
· B2 `release_baseline_check` 第 22 项「外部资源依赖」：由谁创建为空 / 未知 / 不在枚举 → WARN；部署前置无用户确认来源 → WARN。
· B3 第 23 项「配置注释后果」：只写动作 / 自动创建缺权限与后果 → WARN；写了后果不报。
· 第 21 项把 B1 / B4 接入发布期基线检查。
"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(SCRIPTS))
from test_release_baseline_policy import build_root, run_check, by  # noqa: E402
import check_constraint_provenance as CP  # noqa: E402

SCRIPT = SCRIPTS / "check_constraint_provenance.py"


def write(root, rel, text):
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


class ProvenanceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def scan(self):
        return CP.scan(self.root)

    def test_unsourced_prohibition_in_architecture_constraints_is_flagged(self):
        write(self.root, "docs/architecture/架构约束.md", "# 架构约束\n\n- 对象存储桶必须提前手工创建，禁止自动建桶\n")
        f = self.scan()
        self.assertEqual([(x["kind"], x["file"], x["line"]) for x in f], [("constraint", "docs/architecture/架构约束.md", 3)])

    def test_sourced_prohibition_is_not_flagged(self):
        for mark in ("〔来源：用户确认 2026-12-03〕", "〔来源：ADR-012〕〔来源：用户确认 2026-12-03〕", "〔来源：规范 约定 35〕"):
            write(self.root, "docs/architecture/架构约束.md", "- 禁止自动建桶 %s\n" % mark)
            self.assertEqual(self.scan(), [], mark)

    def test_malformed_source_marks_do_not_count(self):
        for mark in ("〔来源：用户确认〕", "〔来源：ADR〕", "〔来源：随便〕", "（来源：ADR-012）", "〔来源：ADR-012〕", "〔来源：代码 code/X.java:1〕"):
            write(self.root, "docs/architecture/架构约束.md", "- 禁止自动建桶 %s\n" % mark)
            self.assertEqual(len(self.scan()), 1, mark)

    def test_status_quo_wording_is_never_flagged(self):
        write(self.root, "docs/architecture/架构约束.md", "- 当前未实现自动建桶（现状，非约束）\n- 对象存储桶由部署前置创建\n")
        self.assertEqual(self.scan(), [])

    def test_examples_quotes_fences_and_tables_are_skipped(self):
        write(self.root, "docs/architecture/架构约束.md",
              "（待填充。示例：）\n- 严格分层，禁止跨层直接调用\n\n## 下一节\n\n> 说明：本节禁止照搬示例\n\n"
              "```\n禁止 在围栏里\n```\n\n| 对象 | 规范 |\n| - | - |\n")
        self.assertEqual(self.scan(), [])

    def test_adr_sections_outside_architecture_dir_are_scanned_but_other_sections_are_not(self):
        write(self.root, "memory/systemPatterns.md",
              "# 系统模式\n\n## 编码约定\n\n- 禁止在 controller 写事务\n\n## ADR-003 存储方案\n\n- 决定：不得引入对象存储自动建桶\n\n## 其它\n\n- 不得 foo\n")
        f = self.scan()
        self.assertEqual([(x["file"], x["line"]) for x in f], [("memory/systemPatterns.md", 9)])

    def test_auto_behavior_claims_need_code_or_test_evidence(self):
        write(self.root, "docs/architecture/技术选型.md", "- 应用会自动创建存储桶\n- 应用会自动创建主题 〔来源：代码 code/a/B.java:12〕\n"
                                                      "- 服务不会自动重试 〔来源：测试 code/a/BTest.java〕\n- 系统不会自动清理 〔来源：用户确认 2026-12-03〕\n")
        f = self.scan()
        self.assertEqual([(x["kind"], x["line"]) for x in f], [("claim", 1), ("claim", 4)], f)

    def test_claim_outside_adr_in_design_is_still_checked(self):
        write(self.root,"docs/design/V1/设计.md","# 设计\n应用会自动创建桶\n")
        self.assertEqual([f['kind'] for f in self.scan()],['claim'])

    def test_option_wording_without_a_modal_is_not_a_claim(self):
        write(self.root, "docs/architecture/技术选型.md", "- 是否改成应用幂等自动创建？\n- 由谁创建：应用自动创建\n")
        self.assertEqual(self.scan(), [])

    def test_deployment_docs_are_scanned_for_claims_only(self):
        write(self.root, "docs/deployment/V0.1.0/README.md", "- 部署时禁止停机\n- 应用不会自动建桶\n")
        f = self.scan()
        self.assertEqual([(x["kind"], x["line"]) for x in f], [("claim", 2)], f)

    def test_cli_json_exit_codes_and_strict(self):
        write(self.root, "docs/architecture/架构约束.md", "- 禁止自动建桶\n")
        cp = subprocess.run([sys.executable, str(SCRIPT), "--root", str(self.root), "--json"], capture_output=True, text=True)
        self.assertEqual(cp.returncode, 0)
        self.assertEqual(json.loads(cp.stdout)["count"], 1)
        cp = subprocess.run([sys.executable, str(SCRIPT), "--root", str(self.root), "--strict"], capture_output=True, text=True)
        self.assertEqual(cp.returncode, 1)

    def test_self_check_passes(self):
        cp = subprocess.run([sys.executable, str(SCRIPT), "--self-check"], capture_output=True, text=True)
        self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
        self.assertIn("PASS", cp.stdout)


class ReleaseWiringTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = build_root(self.tmp.name, visibility="public")
        self.ver = self.root / "docs/deployment/V0.1.0"

    def test_source_marks_are_reported_in_release_baseline_check(self):
        write(self.root, "docs/architecture/架构约束.md", "- 禁止自动建桶\n")
        w = by(run_check(self.root, "V0.1.0"), "warns", "来源标记")
        self.assertTrue(w and "架构约束.md:1" in w[0] and "当前未实现" in w[0], w)

    TABLE = ("| 资源 | 由谁创建 | 不存在时的后果 | 所需账号权限 | 来源 |\n| - | - | - | - | - |\n%s\n")

    def ext(self, rows):
        write(self.ver, "README.md", "# 部署\n\n全新部署走全量轨，升级走增量轨，两套绝不叠加执行。\n\n## 外部资源依赖\n\n" + self.TABLE % rows)
        return run_check(self.root, "V0.1.0")

    def test_blank_unknown_or_out_of_enum_creator_warns(self):
        out = self.ext("| 桶 app-files |  | 上传失败 | 读写 | 〔来源：代码 a/B.java:1〕 |\n"
                       "| 主题 t1 | 未知 | 消费失败 | 订阅 | 〔来源：代码 a/C.java:2〕 |\n"
                       "| 目录 /data | 运维 | 写入失败 | 写 | 〔来源：代码 a/D.java:3〕 |\n")
        w = by(out, "warns", "外部资源依赖")
        self.assertEqual(len(w), 3, w)
        self.assertTrue("为空或未知" in w[0] and "为空或未知" in w[1] and "只能填" in w[2], w)

    def test_valid_rows_do_not_warn(self):
        out = self.ext("| 桶 app-files | 应用自动创建 | 无建桶权限则存储不可用 | 建桶、读写 | 〔来源：代码 a/B.java:1〕 |\n"
                       "| 主题 t1 | 待确认 | 未知 | 订阅 | 〔来源：代码 a/C.java:2〕 |\n")
        self.assertEqual(by(out, "warns", "外部资源依赖"), [])

    def test_deploy_prerequisite_without_user_confirmation_is_flagged_as_pending_risk(self):
        out = self.ext("| 桶 app-files | 部署前置 | 上传失败 | 读写 | 〔来源：代码 a/B.java:1〕 |\n")
        w = by(out, "warns", "外部资源依赖")
        self.assertTrue(w and "是否改成应用幂等自动创建" in w[0], w)
        out = self.ext("| 桶 app-files | 部署前置 | 上传失败 | 读写 | 〔来源：用户确认 2026-12-03〕 |\n")
        self.assertEqual(by(out, "warns", "外部资源依赖"), [])

    def test_document_without_the_table_is_silent(self):
        self.assertEqual(by(run_check(self.root, "V0.1.0"), "warns", "外部资源依赖"), [])


class CommentConsequenceTest(unittest.TestCase):
    def check(self, yml):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = build_root(tmp.name, visibility="public", app_yml=yml)
        return by(run_check(root, "V0.1.0"), "warns", "配置注释后果")

    def test_action_only_comment_warns_and_consequence_comment_passes(self):
        w = self.check("storage:\n  # 须先创建存储桶\n  bucket: app-files\n")
        self.assertTrue(w and "只写了动作" in w[0] and "storage.bucket" in w[0], w)
        self.assertEqual(self.check("storage:\n  # 所以必须先创建存储桶，否则首次上传失败\n  bucket: app-files\n"), [])

    def test_auto_create_needs_permission_and_failure_behavior(self):
        w = self.check("storage:\n  # 默认存储桶，不存在时首次上传自动创建\n  bucket: app-files\n")
        self.assertTrue(w and "所需账号权限" in w[0], w)
        ok = "storage:\n  # 默认存储桶，不存在时首次上传自动创建（账号需有建桶权限；无权限时存储不可用）\n  bucket: app-files\n"
        self.assertEqual(self.check(ok), [])

    def test_comments_without_these_wordings_are_never_flagged(self):
        self.assertEqual(self.check("storage:\n  # 默认存储桶名称\n  bucket: app-files\n"), [])


if __name__ == "__main__":
    unittest.main()
