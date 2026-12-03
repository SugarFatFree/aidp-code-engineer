#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""发布基线策略回归：项目性质（project.visibility）与首个版本的增量轨。

· A3 项目性质：`project.visibility`（internal / public / 未选择）的读取 API、CLI 与
  `release_baseline_check.py` 的凭据口径——internal 下「密码明文」降为 INFO 并标注项目性质，
  public / 未选择沿用现行 ERROR；占位符残留、自有标识等判据不随项目性质放宽。
· A2 首个版本：`docs/deployment` 下没有更早版本即首版，增量轨缺失不是缺陷（INFO 跳过）；
  非首版缺增量且无零变更声明仍是 ERROR。
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
RBC = SCRIPTS / "release_baseline_check.py"
CFG = SCRIPTS / "aidp_config.py"
sys.path.insert(0, str(SCRIPTS))
import aidp_config  # noqa: E402

APP_YML = (
    "spring:\n"
    "  datasource:\n"
    "    # 研发环境取值，换环境必改\n"
    "    url: jdbc:dm://192.0.2.1:5236\n"
    "    # 数据库口令\n"
    "    password: RealPass2026\n"
)


def build_root(base, versions=("V0.1.0",), visibility=None, app_yml=APP_YML, extra_cfg=None,
               incremental=None, zero_decl=None):
    """造最小可判定的 docs/deployment 部署目录；incremental / zero_decl 按版本名给出（缺省：首个版本无增量）。"""
    root = Path(base)
    incremental = incremental or {}
    zero_decl = zero_decl or {}
    if visibility is not None:
        (root / "memory").mkdir(parents=True, exist_ok=True)
        (root / "memory/aidp-config.yaml").write_text(
            "project:\n  name: demo\n  visibility: %s\n" % visibility, encoding="utf-8")
    for v in versions:
        d = root / "docs/deployment" / v
        for sub in ("sql/全量", "配置文件/全量"):
            (d / sub).mkdir(parents=True, exist_ok=True)
        readme = "# 部署\n\n全新部署走全量轨，升级走增量轨，两套绝不叠加执行。\n"
        if zero_decl.get(v):
            readme += "\n本版无增量：配置中心与 SQL 均无变更。\n"
        (d / "README.md").write_text(readme, encoding="utf-8")
        note = "本版无剔除项（已交叉核对）。导出源：192.0.2.20:5236 schema=APP。\nDDL 经 INFORMATION_SCHEMA 元数据视图只读导出；配置经配置中心只读 API 拉取。\n"
        (d / "sql/全量/建表说明.md").write_text(note, encoding="utf-8")
        (d / "配置文件/全量/配置说明.md").write_text(note, encoding="utf-8")
        (d / "sql/全量/01_建表.sql").write_text(
            "CREATE TABLE IF NOT EXISTS T_DEMO (ID INT PRIMARY KEY);\n", encoding="utf-8")
        (d / "配置文件/全量/app.yml").write_text(app_yml, encoding="utf-8")
        for name, text in (extra_cfg or {}).items():
            (d / "配置文件/全量" / name).write_text(text, encoding="utf-8")
        if incremental.get(v):
            (d / "sql/增量").mkdir(parents=True, exist_ok=True)
            (d / "sql/增量/01_加列.sql").write_text("ALTER TABLE T_DEMO ADD COLUMN X INT;\n", encoding="utf-8")
            (d / "配置文件/增量").mkdir(parents=True, exist_ok=True)
            (d / "配置文件/增量/配置项清单.md").write_text("```yaml\na: b\n```\n", encoding="utf-8")
    return root


def run_check(root, version):
    cp = subprocess.run([sys.executable, str(RBC), "--root", str(root), "--version", version, "--json"],
                        capture_output=True, text=True)
    try:
        return json.loads(cp.stdout)
    except ValueError:
        raise AssertionError("release_baseline_check 未输出 JSON：%s\n%s" % (cp.stdout, cp.stderr))


def by(payload, level, check):
    return [x["msg"] for x in payload[level] if x["check"] == check]


class VisibilityConfigApiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name

    def cli(self, *args):
        return subprocess.run([sys.executable, str(CFG), "--root", self.root, *args],
                              capture_output=True, text=True)

    def test_unset_means_needs_choice_and_public_behavior(self):
        state = aidp_config.project_visibility(self.root)
        self.assertIsNone(state["policy"])
        self.assertEqual("public", state["effective"])
        self.assertTrue(state["needs_choice"])
        self.assertEqual("needs-choice", state["status"])

    def test_chosen_values_are_read_back(self):
        for value in ("internal", "public"):
            aidp_config.set_scalar(self.root, "project.visibility", value)
            state = aidp_config.project_visibility(self.root)
            self.assertEqual(value, state["effective"])
            self.assertFalse(state["needs_choice"])
            self.assertEqual("ready", state["status"])

    def test_invalid_value_is_rejected_on_write_and_failsafe_on_read(self):
        with self.assertRaises(ValueError):
            aidp_config.set_scalar(self.root, "project.visibility", "secret")
        self.assertEqual(2, self.cli("set", "project.visibility", "secret").returncode)
        os.makedirs(os.path.join(self.root, "memory"), exist_ok=True)
        Path(self.root, "memory/aidp-config.yaml").write_text("project:\n  visibility: secret\n", encoding="utf-8")
        state = aidp_config.project_visibility(self.root)
        self.assertEqual("invalid", state["status"])
        self.assertEqual("public", state["effective"], "非法值不得放宽凭据策略")
        self.assertTrue(any("visibility" in w for w in aidp_config.config_warnings(self.root)))

    def test_cli_reports_state_with_exit_codes(self):
        pending = self.cli("visibility")
        self.assertEqual(3, pending.returncode)
        self.assertEqual("needs-choice", json.loads(pending.stdout)["status"])
        self.assertEqual(0, self.cli("set", "project.visibility", "internal").returncode)
        ready = self.cli("visibility")
        self.assertEqual(0, ready.returncode)
        self.assertEqual("internal", json.loads(ready.stdout)["effective"])
        self.assertEqual("internal", json.loads(self.cli("show").stdout)["visibility"]["effective"])

    def test_template_declares_the_key_with_null_default(self):
        data = aidp_config._parse(aidp_config.TEMPLATE)
        self.assertIn("visibility", data["project"])
        self.assertIsNone(data["project"]["visibility"])


class CredentialPolicyCheckerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def check(self, visibility, **kw):
        root = build_root(self.tmp.name, visibility=visibility, **kw)
        return run_check(root, "V0.1.0")

    def test_public_and_unset_keep_password_error(self):
        for visibility in ("public", None):
            with self.subTest(visibility=visibility), tempfile.TemporaryDirectory() as td:
                root = build_root(td, visibility=visibility)
                payload = run_check(root, "V0.1.0")
                self.assertTrue(by(payload, "errors", "密码明文"), payload["errors"])

    def test_unset_reports_pending_choice_info_and_public_does_not(self):
        with tempfile.TemporaryDirectory() as td:
            unset = run_check(build_root(td), "V0.1.0")
            self.assertTrue(any("尚未选择" in m for m in by(unset, "notes", "项目性质")), unset["notes"])
        with tempfile.TemporaryDirectory() as td:
            public = run_check(build_root(td, visibility="public"), "V0.1.0")
            self.assertFalse(by(public, "notes", "项目性质"))

    def test_internal_downgrades_password_to_info_marked_with_visibility(self):
        payload = self.check("internal")
        self.assertFalse(by(payload, "errors", "密码明文"), payload["errors"])
        notes = by(payload, "notes", "密码明文")
        self.assertTrue(notes, "降级后仍须留 INFO，不得静默")
        self.assertTrue(all("项目性质=内部" in m for m in notes), notes)
        self.assertEqual("internal", payload["visibility"])

    def test_internal_downgrades_non_yaml_runtime_files_too(self):
        payload = self.check("internal", extra_cfg={"db.properties": "spring.datasource.password=RealPass2026\n"})
        self.assertFalse(by(payload, "errors", "密码明文"), payload["errors"])
        self.assertTrue(any("db.properties" in m for m in by(payload, "notes", "密码明文")))
        with tempfile.TemporaryDirectory() as td:
            public = run_check(build_root(td, visibility="public",
                                          extra_cfg={"db.properties": "spring.datasource.password=RealPass2026\n"}),
                               "V0.1.0")
            self.assertTrue(any("db.properties" in m for m in by(public, "errors", "密码明文")))

    def test_internal_does_not_relax_placeholder_residue(self):
        yml = APP_YML + "    # 令牌\n    token: ${APP_TOKEN:__FILL_ME__}\n"
        payload = self.check("internal", app_yml=yml)
        self.assertTrue(by(payload, "errors", "占位符残留"), payload["errors"])

    def test_public_env_form_with_example_default_is_compliant_real_default_is_not(self):
        ok = "spring:\n  datasource:\n    # 数据库口令（示例值，非真实口令）\n    password: ${DB_PASSWORD:Dm@Example2026}\n"
        bad = "spring:\n  datasource:\n    # 数据库口令\n    password: ${DB_PASSWORD:RealPass2026}\n"
        for text, expect_error in ((ok, False), (bad, True)):
            with self.subTest(expect_error=expect_error), tempfile.TemporaryDirectory() as td:
                payload = run_check(build_root(td, visibility="public", app_yml=text), "V0.1.0")
                self.assertEqual(expect_error, bool(by(payload, "errors", "密码明文")), payload["errors"])

    def test_internal_profile_snapshot_must_keep_source_password_value(self):
        src = "spring:\n  cloud:\n    nacos:\n      password: ${NACOS_PWD:RealPass2026}\n"
        copy = ("# 权威源码：code/backend/svc/bootstrap-prod.yml\n"
                "spring:\n  cloud:\n    nacos:\n      # 配置中心口令\n      password: ${NACOS_PWD:Nacos@Example2026}\n")
        for visibility, expect_error in (("public", False), ("internal", True)):
            with self.subTest(visibility=visibility), tempfile.TemporaryDirectory() as td:
                root = build_root(td, visibility=visibility, app_yml="a: b  # x\n",
                                  extra_cfg={"bootstrap-prod.yml": copy})
                source = root / "code/backend/svc/bootstrap-prod.yml"
                source.parent.mkdir(parents=True)
                source.write_text(src, encoding="utf-8")
                payload = run_check(root, "V0.1.0")
                hits = by(payload, "errors", "引导层同形")
                self.assertEqual(expect_error, bool(hits), payload["errors"])


class FirstVersionIncrementalTest(unittest.TestCase):
    def check(self, versions, target, **kw):
        with tempfile.TemporaryDirectory() as td:
            return run_check(build_root(td, versions=versions, **kw), target)

    def test_first_version_without_incremental_track_is_info_not_error(self):
        payload = self.check(("V0.1.0",), "V0.1.0")
        self.assertFalse(by(payload, "errors", "增量轨存在性"), payload["errors"])
        notes = by(payload, "notes", "增量轨存在性")
        self.assertEqual(2, len(notes), notes)
        self.assertTrue(all("首个版本" in m for m in notes), notes)

    def test_non_first_version_without_incremental_or_declaration_is_error(self):
        payload = self.check(("V0.1.0", "V0.2.0"), "V0.2.0")
        self.assertEqual(2, len(by(payload, "errors", "增量轨存在性")), payload["errors"])

    def test_non_first_version_with_zero_change_declaration_passes(self):
        payload = self.check(("V0.1.0", "V0.2.0"), "V0.2.0", zero_decl={"V0.2.0": True})
        self.assertFalse(by(payload, "errors", "增量轨存在性"), payload["errors"])

    def test_first_version_with_incremental_content_is_still_recognised(self):
        payload = self.check(("V0.1.0",), "V0.1.0", incremental={"V0.1.0": True})
        self.assertFalse(by(payload, "errors", "增量轨存在性"))
        self.assertTrue(any("有产出" in m for m in by(payload, "notes", "增量轨存在性")))

    def test_version_numbers_compare_numerically_not_lexically(self):
        payload = self.check(("V0.9.0", "V0.11.0"), "V0.11.0")
        self.assertEqual(2, len(by(payload, "errors", "增量轨存在性")), "V0.9.0 早于 V0.11.0，后者不是首版")
        payload = self.check(("V0.11.0", "V0.9.0"), "V0.9.0")
        self.assertFalse(by(payload, "errors", "增量轨存在性"), "V0.9.0 是首个版本")

    def test_archive_and_tools_directories_do_not_count_as_earlier_versions(self):
        with tempfile.TemporaryDirectory() as td:
            root = build_root(td, versions=("V0.2.0",))
            for name in ("归档", "tools"):
                (root / "docs/deployment" / name).mkdir()
            payload = run_check(root, "V0.2.0")
            self.assertFalse(by(payload, "errors", "增量轨存在性"), payload["errors"])


class UnattendedPendingChoiceTest(unittest.TestCase):
    """无人值守无法询问：项目性质未选择时沿用 public，并在安装预检里提示待选择（警告，不阻断）。"""

    def test_scheduler_preflight_warns_but_does_not_block_while_unset(self):
        import aidp_scheduler
        with tempfile.TemporaryDirectory() as td:
            os.makedirs(os.path.join(td, "memory"))
            errors, warns = aidp_scheduler.install_preflight(td, "claude", "linux")
            self.assertFalse([e for e in errors if "visibility" in e], errors)
            self.assertTrue(any("project.visibility" in w and "尚未选择" in w for w in warns), warns)
            aidp_config.set_scalar(td, "project.visibility", "public")
            _errors, warns = aidp_scheduler.install_preflight(td, "claude", "linux")
            self.assertFalse(any("project.visibility" in w for w in warns), warns)


REPO = SCRIPTS.parents[1]


class HashInValueTest(unittest.TestCase):
    """口令里的 `#` 不能被当成行内注释起点截断（原 split("#") 会漏检）。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def check(self, **kw):
        root = build_root(self.tmp.name, **kw)
        return run_check(root, "V0.1.0")

    def test_password_starting_with_hash_is_still_flagged(self):
        out = self.check(app_yml='spring:\n  datasource:\n    # 数据库口令\n    password: "#S3cretReal"\n')
        self.assertTrue(by(out, "errors", "密码明文"), out["errors"])

    def test_userinfo_password_containing_hash_is_flagged_in_non_yaml(self):
        out = self.check(extra_cfg={"app.properties": "spring.datasource.url=jdbc:dm://sa:ab#cd9@192.0.2.1:5236\n"})
        self.assertTrue([m for m in by(out, "errors", "密码明文") if "app.properties" in m], out["errors"])

    def test_real_inline_comments_are_still_stripped(self):
        out = self.check(app_yml="spring:\n  datasource:\n    password: Example2026  # 示例值，非真实口令\n")
        self.assertFalse(by(out, "errors", "密码明文"), out["errors"])
        out = self.check(app_yml="app:\n  # 说明\n  mode: prod  # 注释里的 #号 不影响\n")
        self.assertFalse(out["errors"], out["errors"])


class PlaceholderResidueTest(unittest.TestCase):
    """D4：部署 SQL 与部署 / 自测文档的占位残留。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = build_root(self.tmp.name, incremental={"V0.1.0": True})
        self.ver = self.root / "docs/deployment/V0.1.0"

    def sql(self, track, name, text):
        (self.ver / "sql" / track / name).write_text(text, encoding="utf-8")

    def errors(self):
        return by(run_check(self.root, "V0.1.0"), "errors", "占位残留")

    def test_replace_placeholder_and_refusal_check_are_errors_in_incremental_and_full(self):
        text = ("DECLARE\n  v_park_id VARCHAR2(64) := '__REPLACE_WITH_CONFIRMED_PARK_ID__';\nBEGIN\n"
                "  IF v_park_id LIKE '__REPLACE%' THEN\n    RAISE_APPLICATION_ERROR(-20001, '请先替换园区 ID');\n"
                "  END IF;\nEND;\n/\n")
        self.sql("增量", "02_init.sql", text)
        self.sql("全量", "02_seed.sql", text)
        msgs = self.errors()
        self.assertTrue(any("sql/增量/02_init.sql" in m and "__REPLACE" in m for m in msgs), msgs)
        self.assertTrue(any("sql/全量/02_seed.sql" in m and "占位值拒绝执行" in m for m in msgs), msgs)

    def test_replace_with_and_angle_placeholders_are_errors_but_sql_operators_are_not(self):
        self.sql("增量", "03_a.sql", "UPDATE T SET PARK = 'REPLACE_WITH_PARK' WHERE ID = 1;\n")
        self.sql("增量", "04_b.sql", "INSERT INTO T (HOST) VALUES ('<部署域名>');\n")
        self.sql("增量", "05_ok.sql", "SELECT * FROM T WHERE A<B AND C>D AND X <= 3 AND Y <> 4;\n"
                                       "-- 注释里的 <占位> 与 __REPLACE_X__ 不算\nUPDATE T SET OWNER = '<测试账号>';\n")
        msgs = self.errors()
        self.assertTrue(any("03_a.sql" in m for m in msgs), msgs)
        self.assertTrue(any("04_b.sql" in m for m in msgs), msgs)
        self.assertFalse(any("05_ok.sql" in m for m in msgs), msgs)

    def test_real_value_sql_has_no_residue_and_manual_fill_comment_warns(self):
        self.sql("全量", "02_seed.sql", "INSERT INTO T_LOCK (PARK_ID) SELECT 'agtos-lingo-meeting' FROM DUAL;\n")
        self.assertEqual(self.errors(), [])
        self.sql("增量", "06_hint.sql", "-- 部署前人工填写 PARK_ID\nUPDATE T SET A = 1;\n")
        out = run_check(self.root, "V0.1.0")
        self.assertTrue([m for m in by(out, "warns", "占位残留") if "06_hint.sql" in m], out["warns"])

    def test_env_angle_placeholders_in_docs_warn_while_third_party_ones_stay_allowed(self):
        (self.ver / "README.md").write_text(
            "# 部署\n\n全新部署走全量轨，升级走增量轨，两套绝不叠加执行。\n访问 http://<部署域名>/app 与 <BACKEND_URL>。\n",
            encoding="utf-8")
        doc = self.root / "docs/testing/V0.1.0/研发自测/01_测试环境与账号.md"
        doc.parent.mkdir(parents=True)
        doc.write_text("| 前端 | `<部署域名>` |\n| 账号 | `<测试账号用户名>` `<租户ID>` `<测试文件>` |\n", encoding="utf-8")
        out = run_check(self.root, "V0.1.0")
        warns = by(out, "warns", "占位残留")
        self.assertTrue(any("README.md" in m for m in warns), warns)
        self.assertTrue(any("01_测试环境与账号.md" in m and "× 1" in m for m in warns), warns)
        self.assertFalse(any("<租户ID>" in m or "<测试文件>" in m or "<测试账号用户名>" in m for m in warns), warns)


class SqlDialectIdempotencyTest(unittest.TestCase):
    """A4：建表幂等判据按 project.sql_dialect 可插拔。"""

    DM = ("DECLARE\n  v INT;\nBEGIN\n  SELECT COUNT(*) INTO v FROM USER_TABLES WHERE TABLE_NAME = 'T_DEMO';\n"
          "  IF v = 0 THEN\n    EXECUTE IMMEDIATE 'CREATE TABLE T_DEMO (ID INT PRIMARY KEY)';\n  END IF;\nEND;\n/\n")

    def make(self, dialect, sql):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = build_root(tmp.name, visibility="public")
        text = "project:\n  name: demo\n  visibility: public\n" + (f"  sql_dialect: {dialect}\n" if dialect else "")
        (root / "memory/aidp-config.yaml").write_text(text, encoding="utf-8")
        (root / "docs/deployment/V0.1.0/sql/全量/01_建表.sql").write_text(sql, encoding="utf-8")
        return run_check(root, "V0.1.0")

    def idem_warns(self, out):
        return [m for m in by(out, "warns", "SQL 环境绑定物") if "幂等" in m]

    def test_dameng_catalog_guard_block_is_no_longer_accepted_as_idempotent(self):
        # 契约更新（A1）：「块内查 USER_TABLES + EXECUTE IMMEDIATE」不再算合规幂等——块与独占一行的 `/`
        # 在逐条执行的客户端里整体报错；判据以普通 SQL 的 IF NOT EXISTS 类为准（方言能力表）。
        out = self.make("dameng", self.DM)
        warns = self.idem_warns(out)
        self.assertTrue(warns and "IF NOT EXISTS" in warns[0], warns)
        self.assertTrue(by(out, "errors", "普通SQL"), out["errors"])

    def test_dameng_if_not_exists_counts_as_idempotent(self):
        sql = "CREATE TABLE IF NOT EXISTS T_DEMO (ID INT PRIMARY KEY);\n"
        out = self.make("dameng", sql)
        self.assertEqual(self.idem_warns(out), [])
        self.assertEqual(by(out, "errors", "普通SQL"), [])

    def test_generic_dialect_still_requires_if_not_exists(self):
        warns = self.idem_warns(self.make(None, self.DM))
        self.assertTrue(warns and "IF NOT EXISTS" in warns[0], warns)
        self.assertTrue(self.idem_warns(self.make("mysql", self.DM)))

    def test_dameng_unguarded_create_is_still_reported(self):
        # 契约更新（A1）：原先靠 DM 块算作 1 处幂等；块不再认，改用普通 IF NOT EXISTS 作为那 1 处
        sql = "CREATE TABLE IF NOT EXISTS T_DEMO (ID INT PRIMARY KEY);\nCREATE TABLE T_PLAIN (ID INT);\n"
        warns = self.idem_warns(self.make("dm8", sql))
        self.assertTrue(warns and "2 处 CREATE TABLE、仅 1 处" in warns[0], warns)

    def test_new_dialects_can_be_registered(self):
        import release_baseline_check as RB
        body = "CREATE TABLE T (ID INT) -- guarded-by-tool\n"
        self.assertEqual(RB.create_table_idempotency(body, "tool-db"), (1, 0))
        RB.register_idempotency("tool-family", lambda b, m: "guarded-by-tool" in b, patterns=(r"^tool-db$",))
        try:
            self.assertEqual(RB.create_table_idempotency(body, "tool-db"), (1, 1))
        finally:
            RB._DIALECT_FAMILIES.pop()
            RB._IDEMPOTENCY_RULES.pop("tool-family")


class MissingBaselineStateTest(unittest.TestCase):
    """A4：依赖的 baseline 状态文件缺失 → INFO 并说明跳过，不是 `[Errno 2]` 的 ERROR。"""

    def run_with(self, state=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = build_root(tmp.name, incremental={"V0.1.0": True})
        # 实查委派 check_sql_ledger_comment.py：项目里没有该脚本时本项本就静默跳过，这里必须装上才真走到判定
        (root / ".aidp/scripts").mkdir(parents=True)
        (root / ".aidp/scripts/check_sql_ledger_comment.py").write_bytes(
            (SCRIPTS / "check_sql_ledger_comment.py").read_bytes())
        if state is not None:
            (root / "memory").mkdir(exist_ok=True)
            (root / "memory/.sprint-autopilot-baseline.json").write_text(json.dumps(state), encoding="utf-8")
        return run_check(root, "V0.1.0")

    def test_missing_state_file_is_info_with_skip_explanation(self):
        out = self.run_with()
        self.assertEqual(by(out, "errors", "DDL 注释实查"), [])
        notes = by(out, "notes", "DDL 注释实查")
        self.assertTrue(notes and "不存在" in notes[0] and "跳过" in notes[0], notes)
        self.assertFalse(any("Errno" in e["msg"] for e in out["errors"]), out["errors"])

    def test_state_file_present_without_evidence_is_still_an_error(self):
        out = self.run_with(state={"deployment_sql_checks": {}})
        errors = by(out, "errors", "DDL 注释实查")
        self.assertTrue(errors and "缺少唯一实查记录" in errors[0], errors)


def _text(rel):
    return (REPO / rel).read_text(encoding="utf-8")


def _section(text, start, end):
    i = text.index(start)
    return text[i:text.index(end, i)]


class DeploymentRuleTextTest(unittest.TestCase):
    """规则正文就是契约：约定 37 的新增判据必须写进单一信源，且下游会读到的部署 README / 模板口径一致。"""

    @classmethod
    def setUpClass(cls):
        cls.rules = _text(".aidp/reference/约定细则-5.md")
        cls.sql = _section(cls.rules, "#### 37.3", "#### 37.4")
        cls.cfg = _section(cls.rules, "#### 37.4", "#### 37.5 ")
        cls.layout = _section(cls.rules, "#### 37.2", "#### 37.3")

    def test_d3_structural_data_rows_belong_to_the_full_baseline(self):
        for phrase in ("运行必需的结构性数据行", "锁行", "WHERE NOT EXISTS", "业务数据仍不进全量",
                       "全新部署只需执行全量脚本", "SELECT … FOR UPDATE"):
            self.assertIn(phrase, self.sql)

    def test_d2_deploy_sql_must_not_require_manual_edits(self):
        for phrase in ("不得要求部署前手工修改", "RAISE_APPLICATION_ERROR", "绑定变量", "从配置表", "显式参数"):
            self.assertIn(phrase, self.sql)

    def test_d1_value_source_classification_and_visibility(self):
        for phrase in ("自有系统的值", "第三方或个人的值", "基线环境真实值", "换环境必改", "project.visibility",
                       "internal", "public", "未选择", "aidp_config.py visibility"):
            self.assertIn(phrase, self.cfg)
        self.assertIn("${ENV:真实默认值}", self.cfg, "public 项目里自有标识也写真实默认值，不写无意义占位")

    def test_a1_asset_boundary_is_in_rules_readme_and_template(self):
        for phrase in ("白名单", "黑名单", "运维只拿", "build.sh", "check_deployment_asset_boundary"):
            self.assertIn(phrase, self.layout)
        readme = _text("docs/deployment/README.md")
        for phrase in ("白名单", "黑名单", "运维只拿成品包"):
            self.assertIn(phrase, readme)
        self.assertIn("运维只拿成品包", _text(".aidp/templates/deployment/部署流程.md"))

    def test_a2_first_version_has_no_incremental_track(self):
        self.assertIn("首版没有增量轨", self.layout)
        self.assertIn("零变更声明（37.5-7）只用于非首版", self.layout)
        self.assertIn("首版不建", _text("docs/deployment/README.md"))

    def test_a3_skill_and_config_template_expose_the_choice(self):
        skill = _text("skills/aidp-code-engineer/SKILL.md")
        for phrase in ("--visibility internal|public", "project.visibility", "visibility_needs_choice"):
            self.assertIn(phrase, skill)
        self.assertIn("visibility:", _text("memory/aidp-config.yaml"))
        self.assertNotIn("生产/UAT 凭据不明文入库；", _text(".aidp/AIDP-AGENTS.md"),
                         "下发记忆不得无条件宣布「凭据不入库」，须按项目性质表述")


class SelftestEnvDocRuleTest(unittest.TestCase):
    """D5：「测试环境与账号」类文档的生成规则 + 约定 38.5 的凭据分流随项目性质调整。"""

    @classmethod
    def setUpClass(cls):
        rules = _text(".aidp/reference/约定细则-5.md")
        cls.rules38 = _section(rules, "### 约定 38", "### 约定 41")
        cls.tpl = _text(".aidp/flows/sprint-selftest/step-3-2.md")
        cls.gen = _text(".aidp/flows/sprint-selftest/step-3-1.md")

    def test_38_5_prod_uat_credentials_follow_project_visibility(self):
        sec = _section(self.rules38, "#### 38.5", "#### 38.6")
        for phrase in ("project.visibility", "public / 未选择", "internal", "也可明文写入该文件",
                       "仍须用户显式确认", "memory/.sprint-autopilot-credentials.json", "不得回显"):
            self.assertIn(phrase, sec)

    def test_env_values_come_from_deployment_baseline_by_environment(self):
        sec = _section(self.rules38, "#### 38.3", "#### 38.6")
        for phrase in ("部署基线读取", "按环境", "推导值，未核实", "账号、令牌、租户 ID、测试用文件", "获取方式",
                       "只指向来源，不重复"):
            self.assertIn(phrase, sec)
        for text in (self.tpl, self.gen):
            self.assertIn("推导值，未核实", text)
            self.assertIn("配置文件/全量", text)

    def test_template_has_environment_column_and_no_duplicated_db_password(self):
        self.assertIn("| 系统角色 | 系统名 | 环境 | 前端 URL | 后端 URL | 说明 |", self.tpl)
        self.assertIn("见 <基线配置文件>#<键路径>", self.tpl)
        self.assertIn("project.visibility", self.tpl)

    def test_env_archive_hint_follows_visibility(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "memory").mkdir()
        (root / "docs").mkdir()
        (root / "docs/需求.md").write_text("测试库在 192.0.2.77:5236 账号 SYSDBA 密码 Abc12345\n", encoding="utf-8")
        script = SCRIPTS / "check_env_archive.py"

        def hint(visibility):
            (root / "memory/aidp-config.yaml").write_text(
                "project:\n  name: demo\n  visibility: %s\n" % visibility, encoding="utf-8")
            cp = subprocess.run([sys.executable, str(script), "--root", str(root)], capture_output=True, text=True)
            self.assertEqual(cp.returncode, 1, cp.stdout + cp.stderr)
            return cp.stdout

        self.assertIn("存本机凭据文件", hint("public"))
        internal = hint("internal")
        self.assertIn("也可写入权威文件", internal)
        self.assertNotIn("存本机凭据文件", internal)


if __name__ == "__main__":
    unittest.main()
