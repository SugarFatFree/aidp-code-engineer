#!/usr/bin/env python3
"""SQL 客户端可移植性与参照库执行边界的反例。"""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import sql_split as S
import sql_verify as V
import release_baseline_check as R


class LexicalRegression(unittest.TestCase):
    def test_named_dollar_quote_and_escaped_string_do_not_split(self):
        for sql in ("SELECT $tag$a;b$tag$; SELECT 2;", "SELECT E'a\\';b'; SELECT 2;", "SELECT `semi;colon` FROM T;"):
            expected = 1 if '`' in sql else 2
            self.assertEqual(len(S.split_statements(sql)), expected, sql)

    def test_unterminated_token_is_rejected(self):
        for sql in ("SELECT 'abc", 'SELECT "a', 'SELECT 1; /* open', "SELECT $x$a"):
            with self.subTest(sql=sql), self.assertRaises(ValueError):
                S.split_statements(sql)

    def test_same_line_and_multiline_declarations_are_detected(self):
        self.assertTrue(S.find_blocks("SELECT 1; BEGIN NULL; END;")["anon"])
        self.assertTrue(S.find_blocks("CREATE OR\nREPLACE PROCEDURE P AS BEGIN NULL; END;")["objects"])

    def test_missing_final_semicolon_is_an_error(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t)/'sql/增量'; p.mkdir(parents=True)
            (p/'a.sql').write_text('SELECT 1')
            rep=R.Report(); R.check_sql_plain(Path(t),rep,'dm8')
            self.assertTrue(any('分号' in x['msg'] for x in rep.errors),rep.errors)

    def test_anonymous_dml_block_cannot_use_stored_object_exemption(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/'sql/增量'; p.mkdir(parents=True)
            (p/'a.sql').write_text('-- sql-plain-exempt: 自称存储对象\nBEGIN UPDATE T SET A=1; END;\n/\n')
            rep=R.Report(); R.check_sql_plain(Path(t),rep,'dm8')
            self.assertTrue(rep.errors)

    def test_oracle_version_is_not_assumed_to_support_if_not_exists(self):
        self.assertEqual(R.create_table_idempotency('CREATE TABLE IF NOT EXISTS T (ID INT);','oracle19c'),(1,0))
        self.assertEqual(R.create_table_idempotency('CREATE TABLE IF NOT EXISTS T (ID INT);','dm8'),(1,1))

    def test_fake_source_mark_inside_string_is_not_an_exemption(self):
        self.assertIsNone(S.exemption_reason("SELECT 'abc\n-- sql-plain-exempt: 这是字符串\n';"))


class ExecutionRegression(unittest.TestCase):
    def test_run_requires_explicit_track(self):
        with self.assertRaises(SystemExit) as cm:
            V.main(['run','--version','V1'])
        self.assertEqual(cm.exception.code,2)

    def test_rollback_script_is_not_part_of_forward_execution(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/'docs/deployment/V1/sql/增量';p.mkdir(parents=True)
            for name in ('01_init.sql','99_回滚脚本.sql'):
                (p/name).write_text('SELECT 1;')
            self.assertEqual([x.name for x in V.version_scripts(t,'V1','增量')],['01_init.sql'])

    def test_syntax_error_is_not_expected_and_stops_remaining_statements(self):
        class Fake:
            mask=staticmethod(str)
            calls=0
            def snapshot(self):return 'same'
            def execute(self,sql):self.calls+=1;raise RuntimeError('syntax error')
            def rollback(self):pass
            def expected_error(self,exc):return False
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/'x.sql';p.write_text('-- 重复执行报不存在可忽略\nALTER TABLE T DROP CONSTRAINT C;\nSELECT 2;')
            ex=Fake();details,summary=V.run_statements([V.split_file(p)],ex)
            self.assertEqual(ex.calls,1)
            self.assertEqual(summary['expected_errors'],0)
            self.assertEqual(summary['unexpected_errors'],1)
            self.assertEqual(summary['not_executed'],1)

    def test_mutation_is_not_success_even_when_execution_returns_no_exception(self):
        class Fake:
            mask=staticmethod(str)
            changed=False
            def snapshot(self):return str(self.changed)
            def execute(self,sql):self.changed=True;return {'rowcount':1,'rows':0}
            def rollback(self):pass
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/'x.sql';p.write_text('UPDATE T SET A=1;')
            details,summary=V.run_statements([V.split_file(p)],Fake())
            self.assertEqual(summary['success'],0)
            self.assertEqual(summary['unexpected_errors'],1)


class SqlConfigSafety(unittest.TestCase):
    def test_direct_set_validates_and_inline_parent_is_not_corrupted(self):
        import aidp_config as C
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/'memory/aidp-config.yaml';p.parent.mkdir()
            p.write_text('deployment: {sql_verify: {enabled: false}}\n')
            before=p.read_bytes()
            with self.assertRaises(ValueError):C.set_scalar(t,'deployment.sql_verify.enabled','maybe')
            self.assertEqual(p.read_bytes(),before)
            with self.assertRaises(ValueError):C.set_scalar(t,'deployment.sql_verify.enabled',True)
            self.assertEqual(p.read_bytes(),before)

    def test_record_replaces_block_source_without_leaving_children(self):
        import aidp_config as C
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/'memory/aidp-config.yaml';p.parent.mkdir()
            p.write_text('deployment:\n  sql_verify:\n    enabled: true\n    authorization_source:\n      kind: project-policy\n      user_selected: true\n      request_id: old\n      text: 旧授权\n')
            C.record_sql_verify_authorization(t,'new','新的用户授权')
            self.assertEqual(C.sql_verify(t)['source']['request_id'],'new')


if __name__=='__main__':unittest.main()
