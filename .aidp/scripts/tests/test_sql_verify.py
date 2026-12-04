#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sql_verify.py 回归（约定 37.3-12 / 37.3-13）：离线拆分与计数、缺省关闭 / 未授权拒绝执行、授权后逐条执行汇总、
打码、缺驱动提示、含块脚本拒绝、结果写进建表说明、release_baseline_check 的「SQL逐条验证」核对、配置读取与授权记录。

执行用 stdlib 的 sqlite3 作 DB-API 驱动（不引入任何硬依赖）；它代表「参照库」，不是真实生产库。
"""
import json
import sqlite3
from unittest import mock
import os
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
import aidp_config  # noqa: E402
import sql_verify  # noqa: E402

SV = SCRIPTS / "sql_verify.py"
CFG = SCRIPTS / "aidp_config.py"
FULL = ("-- 全量建表\nCREATE TABLE IF NOT EXISTS T_DEMO (ID INTEGER PRIMARY KEY, NAME TEXT);\n"
        "INSERT INTO T_DEMO (ID, NAME) SELECT 1, 'a;b' WHERE NOT EXISTS (SELECT 1 FROM T_DEMO WHERE ID=1);\n")
INC = ("ALTER TABLE T_DEMO ADD COLUMN X INTEGER;\n"
       "-- 重复执行报不存在可忽略\nALTER TABLE T_DEMO DROP CONSTRAINT UQ_OLD;\n")


def cli(script, *args, env=None, cwd=None):
    e = dict(os.environ)
    for k in ("AIDP_SQL_VERIFY_DRIVER", "AIDP_SQL_VERIFY_CONNECT", "AIDP_SQL_VERIFY_EXECUTOR", "AIDP_REQUEST_ID"):
        e.pop(k, None)
    e.update(env or {})
    return subprocess.run([sys.executable, str(script)] + list(args), capture_output=True, text=True, env=e, cwd=cwd)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = build_root(self.tmp.name, visibility="public")
        d = self.root / "docs/deployment/V0.1.0/sql"
        (d / "全量/01_建表.sql").write_text(FULL, encoding="utf-8")
        (d / "增量").mkdir(parents=True, exist_ok=True)
        (d / "增量/01_改.sql").write_text(INC, encoding="utf-8")
        self.db = str(Path(self.tmp.name) / "ref.db")
        self.env = {"AIDP_SQL_VERIFY_DRIVER": "sqlite3", "AIDP_SQL_VERIFY_CONNECT": json.dumps({"database": self.db})}

    def enable(self, authorize=True):
        r = cli(CFG, "set", "deployment.sql_verify.enabled", "true", "--root", str(self.root))
        self.assertEqual(r.returncode, 0, r.stderr)
        if authorize:
            r = cli(CFG, "sql-verify-authorize", "--request-id", "req-1", "--text", "同意在参照库 ref 上逐条验证部署 SQL",
                    "--root", str(self.root))
            self.assertEqual(r.returncode, 0, r.stderr)

    def task_authorize(self, scope="全量"):
        import entry_context
        for args in (("init","-q"),("config","user.name","Test"),("config","user.email","test@example.test")):
            subprocess.run(["git","-C",str(self.root),*args],check=True,capture_output=True)
        if not hasattr(self,"ctx"):
            result=entry_context.resolve_context(self.root,"sprint-dev",version="V0.1.0",write_set=["docs/deployment/V0.1.0"])
            self.ctx=result["execution_context"]
        r=cli(SV,"authorize","--version","V0.1.0","--scope",scope,"--root",str(self.root),
              "--execution-context",str(self.ctx),"--request-id","req-1","--text","用户授权参照库逐条验证", "--reference-name","reference",env=self.env)
        self.assertEqual(r.returncode,0,r.stdout+r.stderr)

    def run_verify(self, *extra, env=None):
        ctx=["--execution-context",str(self.ctx)] if hasattr(self,"ctx") else []
        return cli(SV,"run","--version","V0.1.0","--scope","全量","--root",str(self.root),*ctx,*extra,env=env if env is not None else self.env)


class SensitiveMaskTest(unittest.TestCase):
    def test_known_values_keep_bounded_ends(self):
        cases = [("token", "abcdefghijkl", "abc****jkl"),
                 ("phone", "12345674567", "123****4567"),
                 ("password", "abcdefg", "a****g"),
                 ("password", "abc", "a****c"),
                 ("password", "ab", "a****b"), ("password", "a", "a****a")]
        for key, value, expected in cases:
            with self.subTest(value=value):
                mask = sql_verify.make_masker({key: value})
                self.assertEqual(mask(value), expected)
                self.assertEqual(mask(mask(value)), expected)

    def test_none_empty_and_previously_masked_values(self):
        mask = sql_verify.make_masker({"password": "ab", "token": "abc****xyz"})
        self.assertIsNone(mask(None))
        self.assertEqual(mask(""), "")
        self.assertEqual(mask("abc****xyz"), "abc****xyz")
        self.assertEqual(mask("ordinary status=ok"), "ordinary status=ok")

    def test_preview_shaped_real_secret_is_not_skipped_by_shape(self):
        # 真实值恰与预览同形时，按形态跳过等于把明文放行（约定 40.6）。
        mask = sql_verify.make_masker({"password": "ab****d"})
        self.assertEqual(mask("failed ab****d"), "failed a****d")
        self.assertEqual(mask('password="ab****d"'), 'password="a****d"')
        self.assertEqual(mask("https://u:ab****d@host/db"), "https://u:a****d@host/db")
        # 已脱敏的 11 位手机号保持幂等，不被二次侵蚀。
        phone = sql_verify.make_masker({"phone": "12345674567"})
        self.assertEqual(phone("123****4567"), "123****4567")
        # 嵌套对象的敏感字段走同一来源优先规则，非敏感字段原样保留。
        nested = json.loads(mask(json.dumps({"password": "ab****d", "status": "ready", "data": [1, 2]})))
        self.assertEqual(nested, {"password": "a****d", "status": "ready", "data": [1, 2]})

    def test_shape_only_preview_is_not_treated_as_already_masked(self):
        # 无来源标记时，非规范形态的“形似预览”按真值硬遮；规范形态（3+3/3+4/1+1）幂等放行。
        mask = sql_verify.make_masker({})
        self.assertEqual(mask('password=ab****d mode=read'), 'password=a****d mode=read')
        self.assertEqual(mask('{"password": "ab****d", "status": "ready"}'),
                         '{"password": "a****d", "status": "ready"}')
        # 已正确脱敏的规范值不二次侵蚀。
        for value in ('abc****fgh', 'a****b'):
            self.assertEqual(mask(f"token={value}"), f"token={value}")
        self.assertEqual(mask('phone=138****5678'), 'phone=138****5678')

    def test_url_userinfo_query_and_nested_redirect_are_masked_separately(self):
        mask = sql_verify.make_masker({})
        url = ("jdbc://user:S3cretPw@host/db?token=abcdefghij&password=xy&mode=read"
               "&redirect=https%3A%2F%2Fx.test%2F%3Fapi_key%3Dnestedsecret")
        out = mask(url)
        from urllib.parse import unquote
        decoded = unquote(out)
        for secret in ("S3cretPw", "abcdefghij", "nestedsecret", "password=xy"):
            self.assertNotIn(secret, decoded)
        for preview in ("S3c****tPw", "abc****hij", "nes****ret", "password=x****y", "mode=read"):
            self.assertIn(preview, decoded)
        self.assertEqual(mask(out), out)

    def test_auth_header_dsn_and_json_nested_fields(self):
        mask = sql_verify.make_masker({})
        text = "Authorization: Bearer abcdefghij; password='S3cretPw'; api_key=othersecret"
        out = mask(text)
        for preview in ("Bearer abc****hij", "S3c****tPw", "oth****ret"):
            self.assertIn(preview, out)
        self.assertEqual(mask(out), out)
        data = {"phone": "12345674567", "nested": [{"token": "abcdefghij", "password": None}], "mode": "read"}
        result = json.loads(mask(json.dumps(data)))
        self.assertEqual(result, {"phone": "123****4567", "nested": [{"token": "abc****hij", "password": None}], "mode": "read"})

    def test_compound_config_and_sensitive_lists_mask_each_value(self):
        mask = sql_verify.make_masker({})
        text = 'endpoint="https://host/?token=abcdefghij&password=S3cretPw"; password="x"'
        out = mask(text)
        self.assertIn("token=abc****hij", out)
        self.assertIn("password=S3c****tPw", out)
        self.assertIn('password="x****x"', out)
        data = {"token": ["abcdefghij", "xy", None, ""], "options": "host=db password=S3cretPw api_key=othersecret"}
        out = json.loads(mask(json.dumps(data)))
        self.assertEqual(out["token"], ["abc****hij", "x****y", None, ""])
        self.assertIn("password=S3c****tPw", out["options"])
        self.assertIn("api_key=oth****ret", out["options"])
        self.assertEqual(mask(json.dumps(out)), json.dumps(out, ensure_ascii=False))

    def test_driver_echo_of_secrets_embedded_in_connection_string(self):
        mask = sql_verify.make_masker({"dsn": "postgres://user:S3cretPw@host/db?token=abcdefghij",
                                       "options": "api_key=othersecret;mode=read"})
        self.assertEqual(mask("failed S3cretPw / abcdefghij / othersecret"),
                         "failed S3c****tPw / abc****hij / oth****ret")

    def test_short_known_values_do_not_rewrite_business_text_or_field_names(self):
        mask = sql_verify.make_masker({"token": "a"})
        self.assertEqual(mask("status=ready token=a id=data"), "status=ready token=a****a id=data")
        mask = sql_verify.make_masker({"token": "status"})
        self.assertEqual(mask("status=ready token=status"), "status=ready token=s****s")
        self.assertEqual(mask("status"), "s****s")

    def test_sensitive_parent_and_url_shaped_password_cannot_bypass_masking(self):
        mask = sql_verify.make_masker({})
        data = {"password": "https://secretvalue", "credentials": {"primary": "abcdefghij", "backup": ["S3cretPw", None]}}
        result = json.loads(mask(json.dumps(data)))
        self.assertEqual(result["password"], "htt****lue")
        self.assertEqual(result["credentials"], {"primary": "abc****hij", "backup": ["S3c****tPw", None]})
        self.assertEqual(mask('password="https://secretvalue"'), 'password="htt****lue"')

    def test_malformed_url_and_encoded_secrets_still_mask_each_field(self):
        mask = sql_verify.make_masker({})
        text = "https://user:S3cretPw@[broken/?token=abcdefghij&password=othersecret"
        out = mask(text)
        for raw in ("S3cretPw", "abcdefghij", "othersecret"):
            self.assertNotIn(raw, out)
        for preview in ("S3c****tPw", "abc****hij", "oth****ret"):
            self.assertIn(preview, out)

    def test_invalid_normalized_url_keeps_context_but_masks_query_values(self):
        mask = sql_verify.make_masker({})
        text = 'https://host／?token=abcdefghijk&mode=read&password=othersecret'
        result = mask(text)
        self.assertNotIn('abcdefghijk', result)
        self.assertNotIn('othersecret', result)
        self.assertIn('token=abc****ijk', result)
        self.assertIn('password=oth****ret', result)
        self.assertIn('https://host／?', result)
        self.assertIn('mode=read', result)
        self.assertEqual(mask(result), result)

    def test_connection_nested_secrets_and_encoded_url_are_not_echoed(self):
        mask = sql_verify.make_masker({"options": [{"password": "a/b?c+d#e"}], "token": "abc****xyz"})
        from urllib.parse import quote, unquote
        raw = "a/b?c+d#e"
        text = "failed with " + quote(raw, safe="") + " https://user:" + quote(raw, safe="") + "@host/path"
        out = unquote(mask(text))
        self.assertNotIn(raw, out)
        self.assertIn("a/b****d#e", out)
        self.assertEqual(mask(out), out)


class OfflineTest(Base):
    def test_split_counts_statements_per_file_and_total(self):
        r = cli(SV, "split", str(self.root / "docs/deployment/V0.1.0/sql/全量"), str(self.root / "docs/deployment/V0.1.0/sql/增量"), "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout)
        self.assertEqual(data["total"], 4)           # 全量 2 条（INSERT 字符串里的分号不拆）+ 增量 2 条
        self.assertTrue(all(f["plain"] for f in data["files"]))

    def test_split_flags_scripts_with_blocks(self):
        f = Path(self.tmp.name) / "b.sql"
        f.write_text("BEGIN\n  NULL;\nEND;\n/\n", encoding="utf-8")
        data = json.loads(cli(SV, "split", str(f), "--json").stdout)
        self.assertFalse(data["files"][0]["plain"])

    def test_count_subcommand_matches_declared_number(self):
        f = Path(self.tmp.name) / "v.sql"
        f.write_text("-- 其他环境须替换共 3 处\n-- 替换项：'p1'\nUPDATE T SET A='p1', B='p1';\nINSERT INTO T VALUES ('p1');\n", encoding="utf-8")
        r = cli(SV, "count", str(f), "--json")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(json.loads(r.stdout)["files"][0]["actual"], 3)
        f.write_text(f.read_text(encoding="utf-8").replace("共 3 处", "共 2 处"), encoding="utf-8")
        self.assertEqual(cli(SV, "count", str(f)).returncode, 1)


class GateTest(Base):
    def test_default_off_refuses_and_writes_not_run_note(self):
        r = self.run_verify("--write-note")
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("未执行（部署前须验证）", r.stdout)
        self.assertFalse(Path(self.db).exists(), "未开启时不得连库")
        note = (self.root / "docs/deployment/V0.1.0/sql/全量/建表说明.md").read_text(encoding="utf-8")
        self.assertIn("SQL 逐条验证：未执行（部署前须验证）", note)

    def test_enabled_without_authorization_refuses(self):
        self.enable(authorize=False)
        self.assertEqual(aidp_config.sql_verify(str(self.root))["status"], "unauthorized")
        r = self.run_verify()
        self.assertEqual(r.returncode, 3, r.stdout)
        self.assertIn("没有用户授权记录", r.stdout)
        self.assertFalse(Path(self.db).exists())

    def test_hand_written_authorization_without_request_id_is_not_accepted(self):
        self.enable(authorize=False)
        cfg = self.root / "memory/aidp-config.yaml"
        cfg.write_text(cfg.read_text(encoding="utf-8").replace(
            "authorization_source: null", "authorization_source: {kind: project-policy, user_selected: true, text: x}"),
            encoding="utf-8")
        st = aidp_config.sql_verify(str(self.root))
        self.assertEqual((st["status"], st["authorized"]), ("unauthorized", False), st)

    def test_status_cli_exit_codes_and_invalid_flag(self):
        self.assertEqual(cli(CFG, "sql-verify", "--root", str(self.root)).returncode, 3)
        self.enable()
        r = cli(CFG, "sql-verify", "--root", str(self.root))
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(json.loads(r.stdout)["status"], "ready")
        self.assertEqual(cli(CFG, "set", "deployment.sql_verify.enabled", "maybe", "--root", str(self.root)).returncode, 2)

    def test_set_three_level_key_keeps_other_content(self):
        cfg = self.root / "memory/aidp-config.yaml"
        before = cfg.read_text(encoding="utf-8")
        self.enable(authorize=False)
        after = cfg.read_text(encoding="utf-8")
        self.assertTrue(after.startswith(before.rstrip("\n")), after)
        self.assertEqual(aidp_config.get(str(self.root), "deployment.sql_verify.enabled"), True)


class RunTest(Base):
    def prepare_reference_db(self):
        import sqlite3
        c = sqlite3.connect(self.db)
        c.execute("CREATE TABLE T_DEMO (ID INTEGER PRIMARY KEY, NAME TEXT)")
        c.execute("INSERT INTO T_DEMO VALUES (1, 'a;b')")
        c.commit()
        c.close()

    def test_authorized_single_track_run_proves_unchanged_state(self):
        self.enable();self.prepare_reference_db();self.task_authorize()
        r=self.run_verify("--json","--write-note")
        self.assertEqual(r.returncode,0,r.stdout+r.stderr)
        out=json.loads(r.stdout)
        self.assertEqual(out["summary"],{"total":2,"executed":2,"success":2,"expected_errors":0,"unexpected_errors":0,"not_executed":0})
        self.assertIn("语句总数 2，成功 2，预期内报错 0，意外报错 0",out["note"])
        self.assertIn("轨道 全量",out["note"])

    def test_unexpected_error_gives_exit_1_and_stops(self):
        self.enable();self.prepare_reference_db()
        p=self.root/"docs/deployment/V0.1.0/sql/全量/02_坏.sql"
        p.write_text("ALTER TABLE NO_SUCH ADD COLUMN Y INTEGER;\nSELECT 2;\n")
        self.task_authorize()
        r=self.run_verify("--json");self.assertEqual(r.returncode,1,r.stdout+r.stderr)
        out=json.loads(r.stdout)
        self.assertEqual(out["summary"]["unexpected_errors"],1)
        self.assertEqual(out["summary"]["not_executed"],1)
        self.assertEqual(out["details"][-1]["file"],"02_坏.sql")

    def test_dml_mutation_fails_and_is_rolled_back(self):
        self.enable();self.prepare_reference_db()
        (self.root/"docs/deployment/V0.1.0/sql/全量/02_dml.sql").write_text("UPDATE T_DEMO SET NAME='changed';\nSELECT 1;")
        self.task_authorize();r=self.run_verify()
        self.assertEqual(r.returncode,1,r.stdout+r.stderr)
        with sqlite3.connect(self.db) as conn:self.assertEqual(conn.execute("SELECT NAME FROM T_DEMO").fetchone()[0],'a;b')

    def test_config_authorization_alone_never_connects(self):
        self.enable();r=self.run_verify()
        self.assertEqual(r.returncode,3,r.stdout+r.stderr)
        self.assertIn("缺执行上下文",r.stdout)
        self.assertFalse(Path(self.db).exists())

    def test_changed_connection_or_script_invalidates_authorization(self):
        self.enable();self.prepare_reference_db();self.task_authorize()
        env=dict(self.env);env["AIDP_SQL_VERIFY_CONNECT"]=json.dumps({"database":self.db,"password":"S3cretPw"})
        r=self.run_verify(env=env)
        self.assertEqual(r.returncode,3,r.stdout+r.stderr);self.assertNotIn("S3cretPw",r.stdout+r.stderr)
        p=self.root/"docs/deployment/V0.1.0/sql/全量/01_建表.sql";p.write_text(p.read_text()+"SELECT 1;")
        self.assertEqual(self.run_verify().returncode,3)

    def test_stale_revision_is_rejected_before_execution(self):
        import entry_context
        self.enable();self.prepare_reference_db();self.task_authorize()
        old=entry_context.load_context(self.root,self.ctx)
        entry_context.revise_context(self.root,self.ctx,additional_grants=["review"],
            authorization_source={"kind":"user-text","request_id":"r2","text":"进行审查"})
        with mock.patch.dict(os.environ,self.env),self.assertRaises(ValueError):
            sql_verify.require_authorization(self.root,old,"V0.1.0","全量")

    def test_masker_hides_secret_values_and_url_userinfo_in_error_text(self):
        mask = sql_verify.make_masker({"user": "u1", "password": "S3cretPw", "api_token": "tok-123"})
        text = mask("ORA-01017 for S3cretPw; token tok-123; jdbc://u1:S3cretPw@host/db")
        self.assertNotIn("S3cretPw", text)
        self.assertNotIn("tok-123", text)
        self.assertIn("u1", text)            # 非敏感键的值不打码

    def test_error_message_from_driver_is_masked_in_details(self):
        class Leaky:
            mask = staticmethod(sql_verify.make_masker({"password": "S3cretPw"}))

            def snapshot(self):return "same"

            def execute(self, sql):
                raise RuntimeError("login failed, password=S3cretPw; endpoint=https://host/?token=abcdefghij")

            def rollback(self):
                pass
        parts = [sql_verify.split_file(self.root / "docs/deployment/V0.1.0/sql/全量/01_建表.sql")]
        details, summary = sql_verify.run_statements(parts, Leaky())
        self.assertEqual(summary["unexpected_errors"], 1)
        self.assertEqual(summary["not_executed"], 1)
        self.assertNotIn("S3cretPw", json.dumps(details, ensure_ascii=False))
        self.assertNotIn("abcdefghij", json.dumps(details, ensure_ascii=False))
        self.assertIn("login failed", details[0]["error"])
        self.assertIn("password=S3c****tPw", details[0]["error"])
        self.assertIn("token=abc****hij", details[0]["error"])

    def test_snapshot_error_keeps_masked_real_cause(self):
        class Leaky:
            mask = staticmethod(sql_verify.make_masker({"password": "S3cretPw"}))
            def snapshot(self):
                raise RuntimeError("snapshot denied for S3cretPw")
        parts = [sql_verify.split_file(self.root / "docs/deployment/V0.1.0/sql/全量/01_建表.sql")]
        details, summary = sql_verify.run_statements(parts, Leaky())
        self.assertEqual(summary["executed"], 0)
        self.assertIn("snapshot denied for S3c****tPw", details[0]["error"])
        self.assertNotIn("S3cretPw", details[0]["error"])

    def test_connection_error_keeps_masked_real_cause(self):
        Path(self.db).touch()
        env = dict(self.env)
        env["AIDP_SQL_VERIFY_CONNECT"] = json.dumps({"database": self.db, "password": "S3cretPw"})
        with mock.patch("sqlite3.connect", side_effect=RuntimeError("connection denied for S3cretPw")):
            with self.assertRaises(sql_verify.ExecutorError) as caught:
                sql_verify.DbapiExecutor(env)
        self.assertIn("connection denied for S3c****tPw", str(caught.exception))
        self.assertNotIn("S3cretPw", str(caught.exception))

    def test_missing_driver_and_connection_info_are_clear_and_do_not_connect(self):
        with self.assertRaisesRegex(sql_verify.ExecutorError,"未安装数据库驱动模块"):
            sql_verify.DbapiExecutor({"AIDP_SQL_VERIFY_DRIVER":"no_such_driver_xyz","AIDP_SQL_VERIFY_CONNECT":"{}"})
        with self.assertRaisesRegex(sql_verify.ExecutorError,"缺连接信息"):
            sql_verify.DbapiExecutor({})

    def test_scripts_with_blocks_are_refused_before_connecting(self):
        self.enable()
        p=self.root/"docs/deployment/V0.1.0/sql/全量/03_块.sql"
        p.write_text("BEGIN\n NULL;\nEND;\n/\n")
        self.task_authorize();r=self.run_verify()
        self.assertEqual(r.returncode,3,r.stdout+r.stderr)
        self.assertFalse(Path(self.db).exists())

    def test_only_marked_missing_constraint_driver_code_is_expected(self):
        class Missing(Exception):
            def __init__(self,code):self.sqlstate=code
        class Fake:
            def snapshot(self):return 'same'
            def execute(self,sql):raise Missing(self.code)
            def rollback(self):pass
            def expected_error(self,exc):return exc.sqlstate=='42704'
        p=self.root/'marked.sql';p.write_text('-- 重复执行报不存在可忽略\nALTER TABLE T DROP CONSTRAINT C;')
        parts=[sql_verify.split_file(p)]
        for code,expected in [('42704',1),('42501',0),('42601',0),('08006',0)]:
            ex=Fake();ex.code=code
            _,summary=sql_verify.run_statements(parts,ex)
            self.assertEqual(summary['expected_errors'],expected,code)
        parts[0]['statements'][0]['expected_missing']=False
        ex=Fake();ex.code='42704'
        self.assertEqual(sql_verify.run_statements(parts,ex)[1]['expected_errors'],0)

    def test_executor_is_pluggable(self):
        calls = []

        class Fake:
            mask = staticmethod(lambda t: t)

            def snapshot(self):return "same"

            def execute(self, sql):
                calls.append(sql)

            def rollback(self):
                pass

            def close(self):
                pass
        sql_verify.register_executor("fake", Fake)
        try:
            parts = [sql_verify.split_file(self.root / "docs/deployment/V0.1.0/sql/全量/01_建表.sql")]
            details, summary = sql_verify.run_statements(parts, sql_verify._EXECUTORS["fake"]())
        finally:
            sql_verify._EXECUTORS.pop("fake")
        self.assertEqual((summary["total"], summary["success"]), (2, 2))
        self.assertEqual(len(calls), 2)


class NoteCheckTest(Base):
    def note(self, line):
        p = self.root / "docs/deployment/V0.1.0/sql/全量/建表说明.md"
        p.write_text(p.read_text(encoding="utf-8") + ("\n" + line + "\n" if line else ""), encoding="utf-8")

    def check(self, level):
        return by(run_check(self.root, "V0.1.0"), level, "SQL逐条验证")

    def test_missing_line_warns_and_not_run_is_info_when_marked(self):
        w = self.check("warns")
        self.assertTrue(w and "缺" in w[0], w)
        self.note("- SQL 逐条验证：未执行（部署前须验证）")
        self.assertEqual(self.check("warns"), [])
        self.assertTrue(self.check("notes"))

    def test_not_run_without_pre_deploy_hint_warns(self):
        self.note("- SQL 逐条验证：未执行")
        self.assertTrue([m for m in self.check("warns") if "部署前须验证" in m])

    def test_executed_line_total_must_match_current_scripts(self):
        files=sql_verify.version_scripts(self.root,"V0.1.0","全量")
        hashes={str(f.relative_to(self.root)):__import__('hashlib').sha256(f.read_bytes()).hexdigest() for f in files}
        self.note(sql_verify.note_line({"total":2,"executed":2,"success":2,"expected_errors":0,"unexpected_errors":0,"not_executed":0},scope="全量",files=hashes))
        self.assertEqual((self.check("warns"), self.check("errors")), ([], []))
        self.assertTrue(self.check("notes") == [])
        (self.root / "docs/deployment/V0.1.0/sql/全量/02_加.sql").write_text("CREATE TABLE IF NOT EXISTS T2 (ID INT);\n", encoding="utf-8")
        w = self.check("warns")
        self.assertTrue(w and "不一致" in w[0], w)

    def test_unexpected_errors_and_inconsistent_numbers_are_errors(self):
        self.note("- SQL 逐条验证：已执行（语句总数 4，成功 2，预期内报错 1，意外报错 1；2026-12-03）")
        e = self.check("errors")
        self.assertTrue(e and "意外报错" in e[0], e)
        self.setUp()
        self.note("- SQL 逐条验证：已执行（语句总数 9，成功 3，预期内报错 1，意外报错 0；2026-12-03）")
        self.assertTrue([m for m in self.check("errors") if "不自洽" in m])

    def test_enabled_authorized_but_still_not_run_warns(self):
        self.enable()
        self.note("- SQL 逐条验证：未执行（部署前须验证）")
        self.assertTrue([m for m in self.check("warns") if "已开启" in m])


if __name__ == "__main__":
    unittest.main()
