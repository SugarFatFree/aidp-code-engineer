#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""skill_release.py 回归：自研技能的可选版本化打包 / 裁剪 / 全程按需。

重点守住三件容易被「绿了但其实没跑」掩盖的事：
  · 空技能根必须 **不适用且不建目录**（脚手架不替项目预建 code/skills/release）；
  · 包结构铁律（SKILL.md 在根、无顶层前缀）与排除项（缓存/凭据/测试）真实生效；
  · 裁剪按**语义版本**倒序，而非字符串序（1.0.9 不能被当成比 1.0.10 新）。
"""
import importlib.util
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]  # .aidp/scripts/tests -> repo


def _load():
    path = REPO / ".aidp" / "scripts" / "skill_release.py"
    spec = importlib.util.spec_from_file_location("skill_release", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


SK = _load()


def _write(root: Path, rel: str, text: str = "x\n"):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def _skill_md(name: str, version: str) -> str:
    return "---\nname: %s\nversion: %s\n---\n# %s\n" % (name, version, name)


class SkillReleaseTest(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory(prefix="aidp-skill-release-test-")
        self.root = Path(self._td.name)
        self.base = self.root / "code" / "skills"
        self.base.mkdir(parents=True)

    def tearDown(self):
        self._td.cleanup()

    def test_no_skills_dir_is_not_applicable_and_creates_nothing(self):
        empty = Path(tempfile.mkdtemp(prefix="aidp-sr-empty-"))
        try:
            res = SK.run(empty, all_=True)
            self.assertFalse(res["applicable"])
            self.assertEqual(res["reason"], "no-seldom-skills")
            self.assertFalse((empty / "code" / "skills" / "release").exists())
            self.assertFalse((empty / "code" / "skills").exists())
        finally:
            import shutil
            shutil.rmtree(empty, ignore_errors=True)

    def test_valid_skill_root_without_skill_md_is_not_applicable(self):
        (self.base / "empty-skill").mkdir()
        res = SK.run(self.root, all_=True)
        self.assertFalse(res["applicable"])
        self.assertFalse((self.base / "release").exists())

    def test_missing_version_is_error(self):
        d = self.base / "noversion"
        d.mkdir()
        _write(d, "SKILL.md", "---\nname: noversion\n---\n")
        res = SK.run(self.root, skill="noversion")
        self.assertTrue(res["errors"])
        self.assertIn("version", res["errors"][0]["reason"])

    def test_name_mismatch_is_error(self):
        d = self.base / "dir-name"
        d.mkdir()
        _write(d, "SKILL.md", _skill_md("other-name", "1.0.0"))
        res = SK.run(self.root, skill="dir-name")
        self.assertTrue(res["errors"])

    def test_manifest_version_drift_is_error(self):
        d = self.base / "drift"
        d.mkdir()
        _write(d, "SKILL.md", _skill_md("drift", "1.0.0"))
        _write(d, "manifest.json", '{"version": "2.0.0"}\n')
        res = SK.run(self.root, skill="drift")
        self.assertTrue(res["errors"])
        self.assertIn("漂移", res["errors"][0]["reason"])

    def test_pack_root_layout_and_exclusions(self):
        d = self.base / "demo"
        d.mkdir()
        _write(d, "SKILL.md", _skill_md("demo", "1.0.0"))
        _write(d, "scripts/a.py", "print(1)\n")
        _write(d, "__pycache__/a.pyc", "x")
        _write(d, "config.json", "{}\n")
        _write(d, "tests/t.py", "x\n")
        _write(d, ".env", "SECRET=1\n")
        _write(d, ".env.local", "SECRET=1\n")
        _write(d, "auth.json", "{}\n")
        _write(d, "auth.token.json", "{}\n")
        res = SK.run(self.root, skill="demo")
        self.assertFalse(res["errors"])
        zpath = self.root / res["results"][0]["built"]
        self.assertTrue(zpath.is_file())
        self.assertEqual(zpath.name, "demo-1.0.0.zip")
        with zipfile.ZipFile(zpath) as z:
            names = z.namelist()
        self.assertIn("SKILL.md", names)
        self.assertIn("scripts/a.py", names)
        self.assertFalse(any(n.startswith("demo/") for n in names), names)
        for bad in ("__pycache__", ".pyc", "config.json", "tests/", ".env", "auth"):
            self.assertFalse(any(bad in n for n in names), (bad, names))

    def test_rollback_release_never_prunes_current(self):
        """回滚发布：已存在更高版本的历史包，本次低版本包绝不能刚写出就被裁掉。"""
        rel = self.base / "release"
        rel.mkdir()
        (rel / "roll-2.0.0.zip").write_bytes(b"old")
        d = self.base / "roll"
        d.mkdir()
        _write(d, "SKILL.md", _skill_md("roll", "1.0.0"))
        res = SK.run(self.root, skill="roll", keep=1)
        self.assertFalse(res["errors"])
        self.assertIsNotNone(res["results"][0]["built"])
        self.assertTrue((rel / "roll-1.0.0.zip").is_file(), "本次包必须保留")
        self.assertFalse((rel / "roll-2.0.0.zip").exists(), "更旧历史包应被裁剪")

    def test_manifest_unparseable_version_is_drift(self):
        d = self.base / "mm"
        d.mkdir()
        _write(d, "SKILL.md", _skill_md("mm", "1.0.0"))
        _write(d, "manifest.json", '{"version": "2.0"}\n')
        self.assertTrue(SK.run(self.root, skill="mm")["errors"])

    def test_failed_build_does_not_leave_empty_release_dir(self):
        d = self.base / "bad"
        d.mkdir()
        _write(d, "SKILL.md", _skill_md("bad", "1.0.0"))
        # 注入一个必然失败的自检：monkeypatch _verify_zip 返回问题
        orig = SK._verify_zip
        SK._verify_zip = lambda p: ["forced"]
        try:
            res = SK.run(self.root, skill="bad")
        finally:
            SK._verify_zip = orig
        self.assertTrue(res["errors"])
        self.assertFalse((self.base / "release").exists(), "构建失败不应遗留空 release/")

    def test_prune_keeps_newest_by_semver(self):
        # 造 1.0.9 / 1.0.10 / 1.0.11 三个旧包 + 本次打包 1.0.12，keep=2
        rel = self.base / "release"
        rel.mkdir()
        for v in ("1.0.9", "1.0.10", "1.0.11"):
            (rel / ("demo-%s.zip" % v)).write_bytes(b"old")
        d = self.base / "demo"
        d.mkdir()
        _write(d, "SKILL.md", _skill_md("demo", "1.0.12"))
        res = SK.run(self.root, skill="demo", keep=2)
        self.assertFalse(res["errors"])
        left = sorted(p.name for p in rel.glob("demo-*.zip"))
        # 语义版本最新两个：1.0.12 与 1.0.11（1.0.9 被淘汰；字符串序会误删 1.0.10/1.0.11 之一）
        self.assertEqual(left, ["demo-1.0.11.zip", "demo-1.0.12.zip"])

    def test_dry_run_writes_nothing(self):
        d = self.base / "dry"
        d.mkdir()
        _write(d, "SKILL.md", _skill_md("dry", "1.0.0"))
        res = SK.run(self.root, skill="dry", dry_run=True)
        self.assertFalse(res["errors"])
        self.assertFalse((self.base / "release").exists())

    def test_all_packages_every_skill(self):
        for name in ("alpha", "beta"):
            d = self.base / name
            d.mkdir()
            _write(d, "SKILL.md", _skill_md(name, "0.1.0"))
        res = SK.run(self.root, all_=True)
        self.assertFalse(res["errors"])
        built = sorted(Path(self.root / r["built"]).name for r in res["results"])
        self.assertEqual(built, ["alpha-0.1.0.zip", "beta-0.1.0.zip"])

    def test_self_check_passes(self):
        self.assertTrue(SK.self_check()["passed"])


if __name__ == "__main__":
    unittest.main()
