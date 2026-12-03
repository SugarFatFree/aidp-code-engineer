#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""version_reverse.py 回归（C1-3：`/version <V> --reverse` 的确定性部件）。

· window：版本边界按 tag 对 / 日期 / 版本自己的 tag 解析；缺边界退出 2，空窗口退出 1。
· check：反向整理标注（与 commit_gate 共用同一常量）、测试结果恒为「未执行 / 待确认」、
  引用的类 / 文件必须存在、凭据泄漏（internal 降为 INFO）。
· nav：新建历史版本目录补导航 README，已有 00_索引.md 时不并存，不改已有结构性 README。
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
VR = SCRIPTS / "version_reverse.py"
sys.path.insert(0, str(SCRIPTS))
import commit_gate  # noqa: E402
import version_reverse as V  # noqa: E402

BANNER = commit_gate.REVERSE_DOC_BANNER


def git(root, *args, date=None):
    env = dict(os.environ)
    if date:
        env["GIT_COMMITTER_DATE"] = env["GIT_AUTHOR_DATE"] = date
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, env=env)


def commit(root, name, text, date, msg):
    p = Path(root) / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", msg, date=date)


def make_repo():
    root = Path(tempfile.mkdtemp())
    for args in (["init", "-q"], ["config", "user.name", "t"], ["config", "user.email", "t@e.com"]):
        git(root, *args)
    return root


def run(root, *args):
    cp = subprocess.run([sys.executable, str(VR), "--root", str(root), *args], capture_output=True, text=True)
    return cp


def write(root, rel, text):
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


class WindowTest(unittest.TestCase):
    def setUp(self):
        self.root = make_repo()
        commit(self.root, "a.txt", "1", "2025-01-10T10:00:00", "init")
        commit(self.root, "a.txt", "2", "2025-02-10T10:00:00", "feat: login")
        git(self.root, "tag", "V0.1.0")
        commit(self.root, "a.txt", "3", "2025-03-10T10:00:00", "feat: orders")
        commit(self.root, "a.txt", "4", "2025-03-20T10:00:00", "fix: orders")
        git(self.root, "tag", "V0.2.0")
        commit(self.root, "a.txt", "5", "2025-05-01T10:00:00", "feat: after release")

    def window(self, *args):
        cp = run(self.root, "window", *args, "--json")
        return cp, (json.loads(cp.stdout) if cp.stdout.strip() else None)

    def test_version_own_tag_uses_previous_tag_as_start(self):
        cp, res = self.window("--version", "V0.2.0")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertEqual((res["boundary_source"], res["from_ref"], res["to_ref"]), ("tag", "V0.1.0", "V0.2.0"))
        self.assertEqual([c["subject"] for c in res["commits"]], ["fix: orders", "feat: orders"])

    def test_first_version_starts_at_first_commit(self):
        cp, res = self.window("--version", "V0.1.0")
        self.assertIsNone(res["from_ref"])
        self.assertEqual(res["commit_count"], 2)

    def test_explicit_tag_pair(self):
        cp, res = self.window("--version", "V0.2.0", "--from-tag", "V0.1.0", "--to-tag", "V0.2.0")
        self.assertEqual(res["commit_count"], 2)

    def test_date_boundary_is_inclusive_of_until_day(self):
        cp, res = self.window("--version", "V0.3.0", "--since", "2025-03-20", "--until", "2025-05-01")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertEqual(res["boundary_source"], "date")
        self.assertEqual(res["date_basis"], "committer-date")
        self.assertEqual([c["subject"] for c in res["commits"]], ["feat: after release", "fix: orders"])

    def test_missing_boundary_is_exit_2(self):
        cp = run(self.root, "window", "--version", "V0.9.0")
        self.assertEqual(cp.returncode, 2)
        self.assertIn("无法确定", cp.stderr)

    def test_tag_and_date_are_mutually_exclusive(self):
        cp = run(self.root, "window", "--version", "V0.2.0", "--to-tag", "V0.2.0", "--since", "2025-01-01")
        self.assertEqual(cp.returncode, 2)

    def test_bad_date_and_unknown_tag(self):
        self.assertEqual(run(self.root, "window", "--version", "V0.3.0", "--since", "2025/01/01").returncode, 2)
        self.assertEqual(run(self.root, "window", "--version", "V0.3.0", "--from-tag", "nope", "--to-tag", "V0.2.0").returncode, 2)

    def test_empty_window_is_exit_1(self):
        cp = run(self.root, "window", "--version", "V0.3.0", "--since", "2030-01-01", "--until", "2030-02-01")
        self.assertEqual(cp.returncode, 1)

    def test_not_a_git_repo_is_exit_2(self):
        d = tempfile.mkdtemp()
        self.assertEqual(run(d, "window", "--version", "V0.1.0", "--since", "2025-01-01").returncode, 2)


class BannerSharedWithCommitGateTest(unittest.TestCase):
    def test_banner_contains_gate_mark_and_gate_accepts_it(self):
        self.assertIn(commit_gate._REVERSE_DOC_MARK, V.REVERSE_DOC_BANNER)
        self.assertIs(V.REVERSE_DOC_BANNER, commit_gate.REVERSE_DOC_BANNER)
        root = make_repo()
        write(root, "docs/requirements/V0.1.0/x.md", BANNER + "\n\n# x\n")
        self.assertTrue(commit_gate.is_reverse_organized_doc(str(root), "docs/requirements/V0.1.0/x.md"))


class CheckTest(unittest.TestCase):
    def setUp(self):
        self.root = make_repo()
        write(self.root, "code/backend/app/src/UserService.java", "public class UserService {}\n")
        write(self.root, "code/backend/app/src/OrderController.java", "public class OrderController {}\n")
        write(self.root, "code/backend/app/application.yml", "a: 1\n")
        git(self.root, "add", "-A")

    def doc(self, rel, body, banner=True):
        write(self.root, rel, (BANNER + "\n\n" if banner else "") + body)

    def check(self, version="V0.1.0"):
        cp = run(self.root, "check", "--version", version, "--json")
        return cp.returncode, json.loads(cp.stdout)

    def codes(self, res, sev="ERROR"):
        return sorted({f["code"] for f in res["findings"] if f["severity"] == sev})

    def test_clean_docs_pass(self):
        self.doc("docs/requirements/V0.1.0/需求.md", "登录由 `UserService` 实现，见 `application.yml` 与 "
                                                   "`code/backend/app/src/OrderController.java:3`。\n")
        rc, res = self.check()
        self.assertEqual((rc, res["errors"]), (0, 0), res)

    def test_missing_banner(self):
        self.doc("docs/design/detail/V0.1.0/设计.md", "# 设计\n", banner=False)
        rc, res = self.check()
        self.assertEqual(rc, 1)
        self.assertEqual(self.codes(res), ["NO_BANNER"])

    def test_missing_class_and_file_references(self):
        self.doc("docs/design/detail/V0.1.0/设计.md",
                 "支付由 `PaymentService.pay()` 完成，配置在 `src/pay/PayConfig.java`，真实存在的 `UserService#find`。\n")
        rc, res = self.check()
        self.assertEqual(rc, 1)
        msgs = [f["message"] for f in res["findings"] if f["code"] == "MISSING_REF"]
        self.assertEqual(len(msgs), 2, msgs)
        self.assertTrue(any("PaymentService" in m for m in msgs) and any("PayConfig.java" in m for m in msgs))

    def test_references_in_code_fences_and_placeholders_are_ignored(self):
        self.doc("docs/design/detail/V0.1.0/设计.md",
                 "```\nFooService bar\n```\n路径 `docs/requirements/{version}/x.md`、`/etc/app/ghost.yml`、`GhostService` 不在围栏外？\n")
        rc, res = self.check()
        self.assertEqual([f["message"] for f in res["findings"] if "{version}" in f["message"]], [])
        self.assertEqual(sum(1 for f in res["findings"] if "ghost.yml" in f["message"]), 0)
        self.assertEqual(sum(1 for f in res["findings"] if "GhostService" in f["message"]), 1)

    def test_class_declared_inside_a_differently_named_file_counts(self):
        write(self.root, "code/backend/app/src/Models.kt", "data class AuditHandler(val x: Int)\n")
        git(self.root, "add", "-A")
        self.doc("docs/design/detail/V0.1.0/设计.md", "审计见 `AuditHandler`。\n")
        rc, res = self.check()
        self.assertEqual(rc, 0, res)

    def test_testing_results_must_be_unexecuted_or_pending(self):
        self.doc("docs/testing/V0.1.0/用例.md",
                 "| 编号 | 用例 | 执行结果 |\n|---|---|---|\n| T1 | 登录 | 未执行 |\n"
                 "| T2 | 下单 | 待确认 |\n| T3 | 支付 | 通过 |\n| T4 | 退款 | |\n\n正文里写通过不算。\n")
        rc, res = self.check()
        self.assertEqual(rc, 1)
        bad = [f for f in res["findings"] if f["code"] == "RESULT_VALUE"]
        self.assertEqual(sorted(f["line"] for f in bad), [7, 8])  # 标注 2 行 + 表头 + 分隔 + T1 T2 → T3=7、T4=8

    def test_result_rule_only_applies_to_testing_docs(self):
        self.doc("docs/requirements/V0.1.0/需求.md", "| 项 | 结果 |\n|---|---|\n| a | 通过 |\n")
        rc, res = self.check()
        self.assertEqual(self.codes(res), [])

    def test_credentials_error_by_default_and_info_when_internal(self):
        self.doc("docs/design/detail/V0.1.0/部署.md",
                 "数据库 password: Abc12345x\n令牌 token=${APP_TOKEN:demo}\n"
                 "| 管理员口令 | Zx9!pass |\n连接 jdbc://u:Pw123456@192.0.2.1/db\n")
        rc, res = self.check()
        self.assertEqual(rc, 1)
        self.assertEqual(sum(1 for f in res["findings"] if f["code"] == "CREDENTIAL" and f["severity"] == "ERROR"), 3)
        write(self.root, "memory/aidp-config.yaml", "project:\n  name: d\n  visibility: internal\n")
        rc, res = self.check()
        self.assertEqual(rc, 0, res)
        self.assertEqual(res["visibility"], "internal")
        info = [f for f in res["findings"] if f["code"] == "CREDENTIAL"]
        self.assertEqual((len(info), {f["severity"] for f in info}), (3, {"INFO"}))

    def test_no_docs_is_not_an_error(self):
        rc, res = self.check("V9.9.9")
        self.assertEqual((rc, res["docs_checked"]), (0, 0))


class NavTest(unittest.TestCase):
    def setUp(self):
        self.root = make_repo()

    def nav(self, *extra):
        cp = run(self.root, "nav", "--version", "V0.1.0", *extra, "--json")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        return json.loads(cp.stdout)

    def test_create_dirs_writes_banner_readme_per_version_dir(self):
        res = self.nav("--create-dirs")
        for fam in ("requirements", "design/detail", "plans", "testing"):
            readme = self.root / f"docs/{fam}/V0.1.0/README.md"
            self.assertTrue(readme.is_file(), fam)
            self.assertTrue(commit_gate.is_reverse_organized_doc(str(self.root), f"docs/{fam}/V0.1.0/README.md"))
        self.assertIn("docs/requirements/V0.1.0/", res["created"])

    def test_nav_without_create_dirs_skips_missing_dirs(self):
        self.assertEqual(self.nav()["created"], [])
        self.assertFalse((self.root / "docs").exists())

    def test_readme_lists_files_and_refreshes(self):
        self.nav("--create-dirs")
        write(self.root, "docs/requirements/V0.1.0/需求.md", BANNER + "\n")
        self.nav()
        self.assertIn("[需求.md](需求.md)", (self.root / "docs/requirements/V0.1.0/README.md").read_text(encoding="utf-8"))

    def test_index_anchor_replaces_generated_readme_but_not_user_readme(self):
        self.nav("--create-dirs")
        write(self.root, "docs/requirements/V0.1.0/00_索引.md", BANNER + "\n")
        write(self.root, "docs/plans/V0.1.0/README.md", "# 我自己写的\n")
        write(self.root, "docs/plans/V0.1.0/00_索引.md", BANNER + "\n")
        res = self.nav()
        self.assertFalse((self.root / "docs/requirements/V0.1.0/README.md").exists())
        self.assertIn("docs/requirements/V0.1.0/README.md", res["removed"])
        self.assertTrue((self.root / "docs/plans/V0.1.0/README.md").is_file(), "用户自己的 README 不删")

    def test_existing_structural_readme_is_untouched_and_hinted(self):
        write(self.root, "docs/requirements/README.md", "# 需求\n")
        res = self.nav("--create-dirs")
        self.assertEqual((self.root / "docs/requirements/README.md").read_text(encoding="utf-8"), "# 需求\n")
        self.assertTrue(any("docs/requirements/README.md 未提及 V0.1.0" in h for h in res["hints"]), res["hints"])


class CliUsageTest(unittest.TestCase):
    def test_bad_version_and_missing_subcommand(self):
        self.assertEqual(run(".", "check", "--version", "0.1").returncode, 2)
        self.assertEqual(run(".").returncode, 2)


if __name__ == "__main__":
    unittest.main()
