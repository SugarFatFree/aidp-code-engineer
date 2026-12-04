#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""旧基线丢失时的升级：静态退休表清理退休配置键、受管区未改动的主记忆不入语义改写队列。

场景：用户先把新版 skill 包整体覆盖到安装位（旧模板快照随之消失），再从安装位就地跑 `scaffold.py upgrade`。
此时「旧模板 ↔ 新模板」的三方比较没有基线，升级必须靠确定性依据（静态退休表、指纹台账）判断，而不是靠旧快照。
"""
import json
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

import _helpers as H
import scaffold_lib as L
import scaffold as S

DEPLOYMENT_BLOCK = (
    "deployment:\n"
    "  # 备份策略沿项目既有设置；null 不授权备份，也不假定当天零次。\n"
    "  # 接入字段与真实记录格式见 .claude/reference/部署操作约定.md。\n"
    "  # DB/完整冷备/迁移快照共用 record_file、max_per_day、timezone。\n"
    "  # commands 仅填既有 argv，skip_args 仅填现有部署脚本实际支持的参数。\n"
    "  # 可选 timeout_seconds：项目备份命令的超时秒数（缺省 3600）。\n"
    "  backup: null\n"
    "\n")


def template_deployment_block():
    """新模板的 deployment 段（SQL 逐条验证开关）原文：旧配置没有它，升级时作为缺失的顶层段补到文件末尾。"""
    text = S.aidp_config.TEMPLATE
    m = re.search(r"(?ms)^deployment:\n.*?(?=^[A-Za-z_][\w-]*:)", text)
    return m.group(0).rstrip("\n") + "\n"


def run_scaffold(root, script, *args):
    p = subprocess.run([sys.executable, str(script), str(root), "--json", *map(str, args)],
                       capture_output=True, text=True, env=H.clean_env(), stdin=subprocess.DEVNULL)
    if p.returncode != 0:
        raise AssertionError(f"scaffold.py → exit {p.returncode}\n{p.stdout}\n{p.stderr}")
    return json.loads(p.stdout)


def install_skill_in_place(root):
    """把当前 skill 包整体覆盖到安装位（模拟用户先同步 skill 包），返回安装位里的 scaffold.py。"""
    dest = root / ".claude/skills/aidp-code-engineer"
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(H.SKILL_DIR, dest, ignore=shutil.ignore_patterns("tests", "__pycache__", ".git"))
    (dest / ".aidp-scaffold-generated").write_text("aidp-code-engineer\n")
    return dest / "scripts/scaffold.py"


def init_project(root):
    run_scaffold(root, H.SCRIPTS / "scaffold.py", "--mode", "init", "--agent", "claude", "--user", "alice")


def with_old_deployment(root, block=DEPLOYMENT_BLOCK):
    config = root / "memory/aidp-config.yaml"
    text = config.read_text(encoding="utf-8")
    # 旧配置早于 deployment.sql_verify：先摘掉新模板自带的 deployment 段，再放回只含退休键的旧段（否则成了重复顶层键）
    text = re.sub(r"(?ms)^deployment:\n.*?(?=^[A-Za-z_][\w-]*:)", "", text, count=1)
    self_marker = "stop_guard:\n"
    assert self_marker in text
    config.write_text(text.replace(self_marker, block + self_marker, 1), encoding="utf-8")
    return config


class StaticRetirementTableTest(unittest.TestCase):
    """退休表本身与清理函数（不依赖任何旧模板快照）。"""

    def test_table_names_deployment_backup_with_version(self):
        entry = next(e for e in S.aidp_config.RETIRED_CONFIG_KEYS if e["path"] == ("deployment", "backup"))
        self.assertEqual(entry["since"], "V1.2.4")

    def test_unchanged_key_comments_and_empty_header_are_removed_together(self):
        have = "cicd:\n  max_retries: 3\n\n" + DEPLOYMENT_BLOCK + "stop_guard:\n  enabled: true\n"
        out, removed, kept, review = S._retire_static_config_keys(have)
        self.assertEqual(out, "cicd:\n  max_retries: 3\n\nstop_guard:\n  enabled: true\n")
        self.assertEqual((removed, kept, review), (["deployment.backup"], [], []))

    def test_every_runtime_home_spelling_of_the_comment_is_recognised(self):
        for home in (".claude", ".agents", ".aidp", ".claude/aidp", ".agents/aidp"):
            block = DEPLOYMENT_BLOCK.replace(".claude/", home + "/")
            with self.subTest(home=home):
                out, removed, _kept, _review = S._retire_static_config_keys("a: 1\n\n" + block + "z: 1\n")
                self.assertEqual(out, "a: 1\n\nz: 1\n")
                self.assertEqual(removed, ["deployment.backup"])

    def test_changed_value_is_kept_untouched(self):
        have = "a: 1\n\n" + DEPLOYMENT_BLOCK.replace("backup: null", "backup: {command: x}") + "z: 1\n"
        out, removed, kept, _review = S._retire_static_config_keys(have)
        self.assertEqual(out, have)
        self.assertEqual((removed, kept), ([], ["deployment.backup"]))

    def test_edited_comment_block_is_kept_while_default_key_goes(self):
        block = DEPLOYMENT_BLOCK.replace("# 可选 timeout_seconds", "# 我们团队的备注 timeout_seconds")
        out, removed, _kept, _review = S._retire_static_config_keys("a: 1\n\n" + block + "z: 1\n")
        self.assertEqual(removed, ["deployment.backup"])
        self.assertIn("我们团队的备注", out)
        self.assertNotIn("backup: null", out)
        self.assertIn("deployment:\n", out, "用户改过的注释仍挂在原段下，不能拆掉段标题")

    def test_inline_user_comments_keep_retired_key_verbatim(self):
        for value in ("null", "~", ""):
            for newline in ("\n", "\r\n"):
                with self.subTest(value=value, newline=newline):
                    have = ("deployment:\n  backup: " + value
                            + " # 团队手写：恢复联系人为值班组\n").replace("\n", newline)
                    out, removed, kept, review = S._retire_static_config_keys(have)
                    self.assertEqual(out, have)
                    self.assertEqual((removed, kept, review), ([], ["deployment.backup"], []))

    def test_sync_config_preserves_inline_comments_and_warns(self):
        from tempfile import TemporaryDirectory
        have = DEPLOYMENT_BLOCK.replace("backup: null", "backup: null # 团队手写：恢复联系人为值班组")
        for previous in (None, DEPLOYMENT_BLOCK.encode()):
            with self.subTest(has_baseline=previous is not None), TemporaryDirectory() as td:
                root = Path(td)
                config = root / "memory/aidp-config.yaml"
                config.parent.mkdir()
                config.write_bytes(have.encode())
                report = S.Report()
                S.sync_config(root, {}, report, S.Backup(root, report), previous_template=previous)
                self.assertTrue(config.read_bytes().startswith(have.rstrip("\n").encode()),
                                "原注释块与行内用户说明必须原样保留")
                self.assertTrue(any("deployment.backup" in warning and "已退休" in warning
                                    for warning in report.warnings), report.warnings)
                once = config.read_bytes()
                S.sync_config(root, {}, S.Report(), S.Backup(root, S.Report()), previous_template=previous)
                self.assertEqual(config.read_bytes(), once)

    def test_user_sibling_keys_keep_the_section(self):
        block = DEPLOYMENT_BLOCK.replace("  backup: null\n", "  backup: null\n  custom_option: keep\n")
        out, removed, _kept, _review = S._retire_static_config_keys("a: 1\n\n" + block + "z: 1\n")
        self.assertEqual(removed, ["deployment.backup"])
        self.assertEqual(out, "a: 1\n\ndeployment:\n  custom_option: keep\n\nz: 1\n")

    def test_clean_is_idempotent_and_crlf_safe(self):
        have = ("a: 1\n\n" + DEPLOYMENT_BLOCK + "z: 1\n").replace("\n", "\r\n")
        once, removed, _k, _r = S._retire_static_config_keys(have)
        self.assertEqual(removed, ["deployment.backup"])
        self.assertEqual(once, "a: 1\r\n\r\nz: 1\r\n")
        again = S._retire_static_config_keys(once)
        self.assertEqual(again, (once, [], [], []))

    def test_unsafe_structure_is_reported_not_edited(self):
        have = "a: &x 1\nb: *x\n\n" + DEPLOYMENT_BLOCK + "z: 1\n"
        out, removed, _kept, review = S._retire_static_config_keys(have)
        self.assertEqual((out, removed), (have, []))
        self.assertTrue(any("deployment.backup" in item for item in review), review)


class RetirementWithoutBaselineTest(unittest.TestCase):
    """从安装位就地升级（旧模板快照已被新包覆盖）：退休键仍按静态表确定性清理。"""

    def test_default_retired_key_and_its_comment_block_are_removed(self):
        with H.TempRepo() as root:
            init_project(root)
            config = with_old_deployment(root)
            before = config.read_text(encoding="utf-8")
            script = install_skill_in_place(root)
            result = run_scaffold(root, script, "--mode", "upgrade")
            after = config.read_text(encoding="utf-8")
            # 契约更新：退休键清掉后，新模板的 deployment（sql_verify）段作为缺失的顶层段补到文件末尾
            self.assertEqual(after, before.replace(DEPLOYMENT_BLOCK, "") + "\n" + template_deployment_block())
            self.assertNotIn("备份策略沿项目既有设置", after, "注释块不得变成孤儿")
            self.assertTrue(any("deployment.backup" in a.get("why", "") for a in result["actions"]), result["actions"])
            self.assertFalse(any("缺少可信旧配置模板" in w for w in result["warnings"]), result["warnings"])
            second = run_scaffold(root, script, "--mode", "upgrade")
            self.assertEqual(config.read_text(encoding="utf-8"), after)
            self.assertFalse(any(a["path"] == "memory/aidp-config.yaml" for a in second["actions"]))

    def test_modified_retired_key_is_kept_with_accurate_note(self):
        with H.TempRepo() as root:
            init_project(root)
            config = with_old_deployment(root, DEPLOYMENT_BLOCK.replace("backup: null", "backup: {command: x}"))
            before = config.read_text(encoding="utf-8")
            result = run_scaffold(root, install_skill_in_place(root), "--mode", "upgrade")
            self.assertIn("backup: {command: x}", config.read_text(encoding="utf-8"))
            self.assertIn("备份策略沿项目既有设置", config.read_text(encoding="utf-8"))
            warnings = "\n".join(result["warnings"])
            self.assertIn("deployment.backup 自 V1.2.4 起已退休", warnings)
            self.assertNotIn("是否想写 development", warnings, "退休键不是拼错，不能建议改成 development")
            self.assertNotIn("缺少可信旧配置模板", warnings)
            self.assertEqual(config.read_text(encoding="utf-8").count("deployment:"), before.count("deployment:"))

    def test_unknown_user_key_still_gets_the_generic_review_warning(self):
        with H.TempRepo() as root:
            init_project(root)
            config = with_old_deployment(root)
            config.write_text(config.read_text(encoding="utf-8") + "\nteam_extra:\n  note: keep\n", encoding="utf-8")
            result = run_scaffold(root, install_skill_in_place(root), "--mode", "upgrade")
            warnings = "\n".join(result["warnings"])
            self.assertIn("team_extra", warnings)
            self.assertIn("team_extra:\n  note: keep", config.read_text(encoding="utf-8"))
            self.assertNotIn("backup: null", config.read_text(encoding="utf-8"))


class UnknownKeyWarningTest(unittest.TestCase):
    def test_retired_key_is_not_reported_as_a_typo(self):
        warnings = S.aidp_config.unknown_key_warnings({"deployment": {"backup": "x"}})
        self.assertEqual(len(warnings), 1, warnings)
        self.assertIn("已退休", warnings[0])
        self.assertNotIn("development", warnings[0])

    def test_real_typo_keeps_its_hint(self):
        # 契约更新：`deployment` 现在是真实顶层段（sql_verify），旧用例的 `deployement` 拼写会正确提示 deployment；
        # 换成仍指向 development 的拼写，保持「真拼错保留提示」的原意
        warnings = S.aidp_config.unknown_key_warnings({"developmnt": {}})
        self.assertIn("是否想写 development", warnings[0])
        self.assertIn("是否想写 deployment", S.aidp_config.unknown_key_warnings({"deployement": {}})[0])


class PristineMainMemoryTest(unittest.TestCase):
    """受管区与脚手架上次写入逐字节一致 ⇒ 没改过 ⇒ 即使旧模板基线丢失也不入语义改写队列。"""

    OLD, NEW_MARK = "开发者母语**英文**", "开发者母语**中文**"

    def prepare(self, root, edit_managed=False):
        init_project(root)
        target = root / "AGENTS.md"
        current = target.read_text(encoding="utf-8")
        self.assertIn(self.NEW_MARK, current)
        old_body = current.replace(self.NEW_MARK, self.OLD)      # 模拟「上一版模板渲染出的正文」
        target.write_text(old_body, encoding="utf-8")
        managed = L.memory_managed_text(old_body).encode("utf-8")
        for label in ("merged:main-memory", "pristine:main-memory"):
            L.uf_record(root, label, managed)
        L.uf_record(root, "template:main-memory", b"previous template")
        if edit_managed:
            target.write_text(old_body.replace("## 语言与沟通偏好", "项目追加：联调窗口周五。\n\n## 语言与沟通偏好"),
                              encoding="utf-8")
        script = install_skill_in_place(root)               # 旧模板快照丢失：安装位已是新包
        import scaffold_marker
        scaffold_marker.write_version(root, "V0.0.1")
        return target, script

    def test_unmodified_managed_region_refreshes_without_queue(self):
        with H.TempRepo() as root:
            target, script = self.prepare(root)
            result = run_scaffold(root, script, "--mode", "upgrade", "--agent", "claude")
            self.assertFalse(result["pending"], result["rewrite_queue"])
            self.assertEqual(result["rewrite_queue"], [])
            text = target.read_text(encoding="utf-8")
            self.assertIn(self.NEW_MARK, text)
            self.assertNotIn(self.OLD, text)
            self.assertEqual((root / "CLAUDE.md").read_text(encoding="utf-8"), "@AGENTS.md\n")
            ledger = L._uf_load(root)
            self.assertEqual(ledger["template:main-memory"], L.sha256((H.SKILL_DIR / L.MEMORY_TPL_REL).read_bytes()))
            self.assertEqual(ledger["pristine:main-memory"], L.sha256(L.memory_managed_text(text).encode("utf-8")))
            again = run_scaffold(root, script, "--mode", "upgrade", "--agent", "claude")
            self.assertEqual(target.read_text(encoding="utf-8"), text)
            self.assertFalse(any(a["path"] in ("AGENTS.md", "CLAUDE.md") for a in again["actions"]))

    def test_unmodified_region_keeps_status_values_and_custom_section(self):
        with H.TempRepo() as root:
            target, script = self.prepare(root)
            body = target.read_text(encoding="utf-8")
            body = body.rstrip("\n") + "\n\n项目自定义补充：发布窗口周五。\n"
            target.write_text(body, encoding="utf-8")
            run_scaffold(root, script, "--mode", "upgrade", "--agent", "claude")
            text = target.read_text(encoding="utf-8")
            self.assertIn("项目自定义补充：发布窗口周五。", L.custom_section(text))
            self.assertEqual(text.count("## 项目自定义"), 1)

    def test_modified_managed_region_is_still_queued_and_kept(self):
        with H.TempRepo() as root:
            target, script = self.prepare(root, edit_managed=True)
            body = target.read_text(encoding="utf-8")
            result = run_scaffold(root, script, "--mode", "upgrade", "--agent", "claude")
            self.assertTrue(result["pending"], result)
            self.assertEqual(target.read_text(encoding="utf-8"), body)
            self.assertIn("项目追加：联调窗口周五。", body)


if __name__ == "__main__":
    unittest.main()
