#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""配置增量回归（约定 37.5）：config_increment.py 键级 diff / 生成 + release_baseline_check 的配置增量检查。

A（强度由 `release.config_increment_gate` 控制，缺省 WARN、显式 error 才 ERROR；首个版本不检查）：
  · A1 全量轨有差异的配置文件，`配置文件/增量/` 须有同名增量文件（清单不能代替）；
  · A2 增量文件键集合 = 两版全量键级 diff 的「新增 + 取值变化」；清单删除项 = diff 删除集合；
"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
RBC = SCRIPTS / "release_baseline_check.py"
CI = SCRIPTS / "config_increment.py"
CFG = SCRIPTS / "aidp_config.py"
sys.path.insert(0, str(SCRIPTS))

PREV_YML = (
    "# 头注释\n"
    "app:\n"
    "  # 超时\n"
    "  timeout: 30\n"
    "  name: demo\n"
    "  old-flag: true\n"
    "sso:\n"
    "  login-url: http://a.example/login\n"
)
NEW_YML = (
    "# 头注释\n"
    "app:\n"
    "  # 超时（本版调大）\n"
    "  timeout: 60\n"
    "  name: demo\n"
    "  # 新增开关\n"
    "  ws-enabled: true\n"
    "sso:\n"
    "  login-url: http://a.example/login\n"
)
NGINX_PREV = "server {\n  listen 80;\n  location / { proxy_pass http://backend:8080; }\n}\n"
NGINX_NEW = ("server {\n  listen 80;\n  location / { proxy_pass http://backend:8080; }\n"
             "  location /ws { proxy_pass http://backend:8080; }\n}\n")
NOTE = ("本版无剔除项（已交叉核对）。导出源：192.0.2.20:5236 schema=APP。\n"
        "DDL 经 INFORMATION_SCHEMA 元数据视图只读导出；配置经配置中心只读 API 拉取。\n")


def put(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def mk_version(root, ver, full, inc=None, manifest=None, readme_extra=""):
    d = Path(root) / "docs/deployment" / ver
    put(d / "README.md", "# 部署\n\n全新部署走全量轨，升级走增量轨，两套绝不叠加执行。\n本版 SQL 无增量。\n" + readme_extra)
    put(d / "sql/全量/建表说明.md", NOTE)
    put(d / "sql/全量/01_建表.sql", "CREATE TABLE IF NOT EXISTS T_DEMO (ID INT PRIMARY KEY);\n")
    put(d / "配置文件/全量/配置说明.md", NOTE)
    for name, text in full.items():
        put(d / "配置文件/全量" / name, text)
    for name, text in (inc or {}).items():
        put(d / "配置文件/增量" / name, text)
    if manifest is not None:
        put(d / "配置文件/增量/配置项清单.md", manifest)
    return d


def set_gate(root, value):
    put(Path(root) / "memory/aidp-config.yaml", "release:\n  config_increment_gate: %s\n" % value)


def run_rbc(root, version):
    cp = subprocess.run([sys.executable, str(RBC), "--root", str(root), "--version", version, "--json"],
                        capture_output=True, text=True)
    try:
        return json.loads(cp.stdout)
    except ValueError:
        raise AssertionError("release_baseline_check 未输出 JSON：%s\n%s" % (cp.stdout, cp.stderr))


def by(payload, level, check):
    return [x["msg"] for x in payload[level] if x["check"] == check]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)


# ───────────────────────── config_increment.py ─────────────────────────

class KeyDiffTest(Base):
    def test_diff_splits_added_changed_removed(self):
        import config_increment as ci
        d = ci.diff_maps(ci.leaf_map(PREV_YML), ci.leaf_map(NEW_YML))
        self.assertEqual({"app.ws-enabled": "true"}, d["added"])
        self.assertEqual({"app.timeout": {"old": "30", "new": "60"}}, d["changed"])
        self.assertEqual({"app.old-flag": "true"}, d["removed"])

    def test_comment_only_and_whitespace_change_is_not_a_diff(self):
        mk_version(self.root, "V0.1.0", {"a.yml": "a:\n  b: 1\n"})
        mk_version(self.root, "V0.2.0", {"a.yml": "# 新注释\na:\n  # 说明\n  b:   1   # x\n"})
        cp = subprocess.run([sys.executable, str(CI), "diff", "--root", str(self.root), "--version", "V0.2.0"],
                            capture_output=True, text=True)
        self.assertEqual(0, cp.returncode, cp.stderr)
        self.assertEqual([], json.loads(cp.stdout)["files"])

    def test_properties_and_list_and_block_scalar(self):
        import config_increment as ci
        props = ci.leaf_map("a.b=1\nc.d : two\n# x\n", "x.properties")
        self.assertEqual({"a.b": "1", "c.d": "two"}, props)
        yml = ci.leaf_map("k:\n  - a\n  - b\nm: |\n  l1\n  l2\n")
        self.assertEqual({"k": "- a\n- b", "m": "l1\nl2"}, yml)

    def test_first_version_has_nothing_to_diff(self):
        mk_version(self.root, "V0.1.0", {"a.yml": "a: 1\n"})
        cp = subprocess.run([sys.executable, str(CI), "diff", "--root", str(self.root), "--version", "V0.1.0"],
                            capture_output=True, text=True)
        out = json.loads(cp.stdout)
        self.assertTrue(out["first_version"])
        self.assertEqual([], out["files"])


class GenerateTest(Base):
    def setUp(self):
        super().setUp()
        mk_version(self.root, "V0.1.0", {"app.yml": PREV_YML, "nginx.conf": NGINX_PREV})
        self.new = mk_version(self.root, "V0.2.0", {"app.yml": NEW_YML, "nginx.conf": NGINX_NEW})

    def gen(self, *extra):
        return subprocess.run([sys.executable, str(CI), "generate", "--root", str(self.root),
                               "--version", "V0.2.0", *extra], capture_output=True, text=True)

    def test_dry_run_writes_nothing(self):
        cp = self.gen()
        self.assertEqual(0, cp.returncode, cp.stderr)
        self.assertFalse((self.new / "配置文件/增量").exists())

    def test_write_produces_only_changed_keys_keeping_comments_and_lists_removed(self):
        import config_increment as ci
        cp = self.gen("--write")
        self.assertEqual(0, cp.returncode, cp.stderr)
        text = (self.new / "配置文件/增量/app.yml").read_text(encoding="utf-8")
        self.assertEqual({"app.timeout", "app.ws-enabled"}, set(ci.leaf_map(text)))
        self.assertIn("# 超时（本版调大）", text)            # 原注释随键保留
        self.assertIn("#   app.old-flag", text)             # 删除项写文末注释
        self.assertNotIn("app.name", "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#")))

    def test_directive_files_are_not_auto_generated_but_called_out(self):
        cp = self.gen("--write")
        self.assertFalse((self.new / "配置文件/增量/nginx.conf").exists())
        self.assertIn("nginx.conf", cp.stdout)
        self.assertIn("人工", cp.stdout)

    def test_existing_increment_file_is_not_overwritten_without_force(self):
        put(self.new / "配置文件/增量/app.yml", "app:\n  timeout: 99\n")
        self.gen("--write")
        self.assertIn("99", (self.new / "配置文件/增量/app.yml").read_text(encoding="utf-8"))
        self.gen("--write", "--force")
        self.assertIn("60", (self.new / "配置文件/增量/app.yml").read_text(encoding="utf-8"))

    def test_manifest_draft_is_index_only_no_yaml_and_matches_diff(self):
        import config_increment as ci
        out = self.root / "m.md"
        self.gen("--write", "--manifest-out", str(out))
        text = out.read_text(encoding="utf-8")
        self.assertNotIn("```", text)
        rows = ci.parse_manifest(text)
        self.assertEqual({("app.yml", "app.ws-enabled")}, rows["added"])
        self.assertEqual({("app.yml", "app.timeout")}, rows["changed"])
        self.assertEqual({("app.yml", "app.old-flag")}, rows["removed"])

    def test_first_version_generates_nothing(self):
        cp = subprocess.run([sys.executable, str(CI), "generate", "--root", str(self.root),
                             "--version", "V0.1.0", "--write"], capture_output=True, text=True)
        self.assertEqual(0, cp.returncode)
        self.assertIn("首个版本", cp.stdout)
        self.assertFalse((self.root / "docs/deployment/V0.1.0/配置文件/增量").exists())

    def test_generated_increment_passes_the_checker_end_to_end(self):
        """生成物必须自洽：config_increment 生成 → release_baseline_check 的 A1/A2 零报告（nginx 块另由人写）。"""
        out = self.new / "配置文件/增量/配置项清单.md"
        self.gen("--write", "--manifest-out", str(out))
        put(self.new / "配置文件/增量/nginx.conf",
            "# 片段，禁止整文件覆盖现网；插入位置：server 块内；生效：nginx -s reload\n"
            "location /ws { proxy_pass http://backend:8080; }\n")
        set_gate(self.root, "error")
        payload = run_rbc(self.root, "V0.2.0")
        self.assertEqual([], by(payload, "errors", "增量同名文件"))
        self.assertEqual([], by(payload, "errors", "增量键级一致"), payload["errors"])


class GateConfigTest(Base):
    def cli(self, *args):
        return subprocess.run([sys.executable, str(CFG), "--root", str(self.root), *args], capture_output=True, text=True)

    def test_default_is_warn(self):
        import aidp_config
        st = aidp_config.config_increment_gate(str(self.root))
        self.assertEqual("warn", st["effective"])
        self.assertIsNone(st["policy"])
        self.assertEqual("default", st["status"])

    def test_error_is_explicit_opt_in_and_invalid_falls_back_to_warn(self):
        import aidp_config
        set_gate(self.root, "error")
        self.assertEqual("error", aidp_config.config_increment_gate(str(self.root))["effective"])
        set_gate(self.root, "strict")
        st = aidp_config.config_increment_gate(str(self.root))
        self.assertEqual(("invalid", "warn"), (st["status"], st["effective"]))
        self.assertTrue(any("config_increment_gate" in w for w in aidp_config.config_warnings(str(self.root))))

    def test_cli_set_validates_and_template_declares_warn(self):
        import aidp_config
        self.assertEqual(2, self.cli("set", "release.config_increment_gate", "strict").returncode)
        self.assertEqual(0, self.cli("set", "release.config_increment_gate", "error").returncode)
        self.assertEqual("error", json.loads(self.cli("config-increment-gate").stdout)["effective"])
        data = aidp_config._parse(aidp_config.TEMPLATE)
        self.assertEqual("warn", data["release"]["config_increment_gate"])


# ───────────────────────── A：release_baseline_check ─────────────────────────

class IncrementCheckerTest(Base):
    def two_versions(self, inc=None, manifest=None, gate=None, full_new=None):
        mk_version(self.root, "V0.1.0", {"app.yml": PREV_YML, "nginx.conf": NGINX_PREV})
        mk_version(self.root, "V0.2.0", full_new or {"app.yml": NEW_YML, "nginx.conf": NGINX_NEW},
                   inc=inc, manifest=manifest)
        if gate:
            set_gate(self.root, gate)
        return run_rbc(self.root, "V0.2.0")

    GOOD_INC = {
        "app.yml": "app:\n  # 超时（本版调大）\n  timeout: 60\n  # 新增开关\n  ws-enabled: true\n"
                   "\n# 删除项：\n#   app.old-flag\n",
        "nginx.conf": "# 片段，禁止整文件覆盖现网；插入位置 server 块内；生效 nginx -s reload\n"
                      "location /ws { proxy_pass http://backend:8080; }\n",
    }
    GOOD_MANIFEST = ("# 清单\n\n## 新增\n\n| 文件 | 配置项 | 说明 |\n|---|---|---|\n| `app.yml` | `app.ws-enabled` | |\n\n"
                     "## 取值变化\n\n| 文件 | 配置项 | 说明 |\n|---|---|---|\n| `app.yml` | `app.timeout` | |\n\n"
                     "## 删除\n\n| 文件 | 配置项 | 说明 |\n|---|---|---|\n| `app.yml` | `app.old-flag` | |\n")

    def test_missing_same_name_file_is_warn_by_default(self):
        p = self.two_versions(inc={}, manifest=self.GOOD_MANIFEST)
        msgs = by(p, "warns", "增量同名文件")
        self.assertEqual(1, len(msgs), p)
        self.assertIn("app.yml", msgs[0])
        self.assertIn("nginx.conf", msgs[0])
        self.assertEqual([], by(p, "errors", "增量同名文件"))

    def test_missing_same_name_file_is_error_when_gate_is_error(self):
        p = self.two_versions(inc={}, manifest=self.GOOD_MANIFEST, gate="error")
        self.assertEqual(1, len(by(p, "errors", "增量同名文件")), p)
        self.assertFalse(p["ok"])

    def test_manifest_alone_does_not_count_as_increment_file(self):
        p = self.two_versions(inc={}, manifest="# 清单\n", gate="error")
        self.assertTrue(by(p, "errors", "增量同名文件"))

    def test_complete_increment_is_clean_even_with_error_gate(self):
        p = self.two_versions(inc=self.GOOD_INC, manifest=self.GOOD_MANIFEST, gate="error")
        for check in ("增量同名文件", "增量键级一致"):
            self.assertEqual([], by(p, "errors", check), p["errors"])
            self.assertEqual([], by(p, "warns", check), p["warns"])

    def test_unchanged_file_needs_no_increment_file(self):
        full = {"app.yml": NEW_YML, "nginx.conf": NGINX_NEW}
        mk_version(self.root, "V0.1.0", full)
        mk_version(self.root, "V0.2.0", full)
        set_gate(self.root, "error")
        p = run_rbc(self.root, "V0.2.0")
        self.assertEqual([], by(p, "errors", "增量同名文件"))
        self.assertEqual([], by(p, "errors", "增量键级一致"))

    def test_first_version_is_not_checked(self):
        mk_version(self.root, "V0.1.0", {"app.yml": NEW_YML})
        set_gate(self.root, "error")
        p = run_rbc(self.root, "V0.1.0")
        self.assertEqual([], by(p, "errors", "增量同名文件") + by(p, "warns", "增量同名文件"))
        self.assertTrue(any("首个版本" in m for m in by(p, "notes", "增量同名文件")))

    def test_increment_missing_a_changed_key_is_flagged(self):
        inc = dict(self.GOOD_INC, **{"app.yml": "app:\n  timeout: 60\n"})
        p = self.two_versions(inc=inc, manifest=self.GOOD_MANIFEST)
        msgs = by(p, "warns", "增量键级一致")
        self.assertTrue(any("app.ws-enabled" in m for m in msgs), msgs)

    def test_increment_carrying_an_unchanged_key_is_flagged(self):
        inc = dict(self.GOOD_INC, **{"app.yml": "app:\n  timeout: 60\n  name: demo\n  ws-enabled: true\n"})
        p = self.two_versions(inc=inc, manifest=self.GOOD_MANIFEST)
        msgs = by(p, "warns", "增量键级一致")
        self.assertTrue(any("app.name" in m for m in msgs), msgs)

    def test_key_mismatch_becomes_error_with_gate(self):
        inc = dict(self.GOOD_INC, **{"app.yml": "app:\n  timeout: 60\n"})
        p = self.two_versions(inc=inc, manifest=self.GOOD_MANIFEST, gate="error")
        self.assertTrue(by(p, "errors", "增量键级一致"))

    def test_manifest_removed_set_must_equal_diff_removed(self):
        bad = self.GOOD_MANIFEST.replace("| `app.yml` | `app.old-flag` | |", "| `app.yml` | `app.other` | |")
        p = self.two_versions(inc=self.GOOD_INC, manifest=bad)
        msgs = by(p, "warns", "增量键级一致")
        self.assertTrue(any("删除" in m and "app.old-flag" in m and "app.other" in m for m in msgs), msgs)

    def test_manifest_added_row_without_diff_source_is_flagged(self):
        bad = self.GOOD_MANIFEST.replace("`app.ws-enabled`", "`app.ghost`")
        p = self.two_versions(inc=self.GOOD_INC, manifest=bad)
        self.assertTrue(any("app.ghost" in m for m in by(p, "warns", "增量键级一致")))

    def test_directive_increment_must_be_fragment_marked_and_not_whole_file(self):
        unmarked = dict(self.GOOD_INC, **{"nginx.conf": "location /ws { proxy_pass http://backend:8080; }\n"})
        p = self.two_versions(inc=unmarked, manifest=self.GOOD_MANIFEST)
        self.assertTrue(any("禁止整文件覆盖现网" in m for m in by(p, "warns", "增量键级一致")))
        whole = dict(self.GOOD_INC, **{"nginx.conf": "# 片段，禁止整文件覆盖现网\n" + NGINX_NEW})
        p = self.two_versions(inc=whole, manifest=self.GOOD_MANIFEST)
        self.assertTrue(any("整份文件" in m for m in by(p, "warns", "增量键级一致")))

    def test_increment_file_for_unchanged_file_is_flagged(self):
        full = {"app.yml": NEW_YML}
        mk_version(self.root, "V0.1.0", full)
        mk_version(self.root, "V0.2.0", full, inc={"app.yml": "app:\n  timeout: 60\n"})
        p = run_rbc(self.root, "V0.2.0")
        self.assertTrue(by(p, "warns", "增量键级一致"))

    def test_increment_only_config_dir_counts_as_presence(self):
        """增量轨只有同名增量配置文件（无清单 .md）也算「有产出」，不得误报存在性 ERROR。"""
        mk_version(self.root, "V0.1.0", {"app.yml": PREV_YML})
        mk_version(self.root, "V0.2.0", {"app.yml": NEW_YML}, inc={"app.yml": self.GOOD_INC["app.yml"]})
        p = run_rbc(self.root, "V0.2.0")
        self.assertFalse([m for m in by(p, "errors", "增量轨存在性") if "配置文件" in m], p["errors"])



if __name__ == "__main__":
    unittest.main()
