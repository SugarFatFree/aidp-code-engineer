#!/usr/bin/env python3
"""真实上下文 → Phase 3.3 授权判定 → skeleton/final 终审门。"""
import ast
import hashlib
import json
import os
import re
import textwrap
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import entry_context as entry

GATE = SCRIPTS / "autopilot-ceremony-gate.py"
VERSION = "V1.0.0"
BUILD = VERSION + "_build1001"


class AuditAuthorizationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="aidp-audit-policy-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "app.py").write_text("value = 1\n")
        self.baseline = self.root / "memory/.sprint-autopilot-baseline.json"
        self.source = {"kind": "explicit-command", "request_id": "test-request",
                       "command": "/sprint-autopilot", "options": ["--skip-dev"]}
        self.resolved = entry.resolve_autopilot_root(self.root, VERSION, authorization_source=self.source)
        self.context = self.resolved["execution_context"]
        self.vn = {"current_build": BUILD, "builds": [{"build": BUILD}],
                   "execution_context": self.context, "autopilot_root_context": self.context,
                   "autopilot_entry_mode": "test-only", "will_browser_test": False}
        self.data = {"versions": {VERSION: self.vn},
                     "notify_probe": {"available": False, "enabled": False, "detail": "fixture"}}
        self.save()
        payload = {"version": VERSION, "build": BUILD, "buildNo": 1001,
                   "overview": {"statusKind": "done", "featureRate": 1, "testPassRate": 1,
                                "coverage": 1, "pendingCount": 0, "autoFixedCount": 0, "riskLevel": "低"},
                   "steps": [], "features": [], "defects": [], "cases": [],
                   "testSummary": {"total": 0, "pass": 0, "fail": 0, "passRate": None},
                   "risks": [], "todos": []}
        draft = self.root / "input.json"
        draft.write_text(json.dumps(payload))
        made = self.run_script(SCRIPTS / "emit-report.py", "--repo-root", str(self.root),
            "--templates-root", str(SCRIPTS.parent / "templates/reports"), "--kind", "exec",
            "--version", VERSION, "--build", BUILD, "--data", str(draft), "--record-baseline", "0")
        self.assertEqual(made.returncode, 0, made.stdout + made.stderr)
        self.data["report_deliveries"] = {BUILD: {"exec_report": {"delivery": "local"}}}
        self.save()

    def run_script(self, script, *args):
        env = dict(os.environ)
        env.pop("AIDP_EXECUTION_CONTEXT", None)
        return subprocess.run([sys.executable, str(script), *args], cwd=self.root, env=env,
                              capture_output=True, text=True, timeout=30)

    def save(self):
        self.baseline.parent.mkdir(parents=True, exist_ok=True)
        self.baseline.write_text(json.dumps(self.data))

    def grant_audit(self):
        entry.revise_context(self.root, self.context, additional_grants=["docs-audit"],
            authorization_source={"kind": "user-text", "request_id": "audit-request",
                                  "text": "本 build 另外执行文档终审"})

    def report(self, build=BUILD, overall="pass"):
        path = self.root / f"docs/audit/{VERSION}/version-output-audit-{build}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"# 本 build 终审\n\noverall: {overall}\n")
        return path

    def gate(self, stage="skeleton", *extra):
        return self.run_script(GATE, "check", "--repo-root", str(self.root), "--version", VERSION,
            "--build", BUILD, "--stage", stage, "--notify", "0", "--will-browser-test", "0",
            "--no-advance-run-state", *extra)

    def policy(self, *extra):
        return self.run_script(GATE, "audit-policy", "--repo-root", str(self.root),
                               "--version", VERSION, "--build", BUILD, *extra)

    def assert_policy_error(self, *extra):
        result = self.policy(*extra)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)["status"], "UNVERIFIED")

    def test_skip_dev_without_scale_or_report_passes_both_stages_as_not_requested(self):
        for stage in ("skeleton", "final"):
            with self.subTest(stage=stage):
                result = self.gate(stage)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("NOT_REQUESTED", result.stdout)
                self.assertNotIn("终审结论", result.stdout)
        self.assertFalse((self.root / f"docs/audit/{VERSION}").exists())
        self.assertNotIn("needs_human", json.loads(self.baseline.read_text())["versions"][VERSION])

    def test_authorized_audit_required_even_in_test_only_mode_and_exact_build(self):
        self.grant_audit()
        self.report(VERSION + "_build1000")
        for stage in ("skeleton", "final"):
            result = self.gate(stage)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn("非本 build", result.stdout)
            self.assertNotIn("NOT_REQUESTED", result.stdout)
        self.report()
        for stage in ("skeleton", "final"):
            result = self.gate(stage)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("overall=pass", result.stdout)

    def test_authorized_block_still_blocks(self):
        self.grant_audit()
        self.report(overall="block")
        result = self.gate()
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("overall=block", result.stdout)

    def test_policy_reuses_persisted_authorization_and_is_read_only(self):
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        result = self.policy()
        self.assertEqual(result.returncode, 0, result.stderr)
        policy = json.loads(result.stdout)
        self.assertEqual(policy["status"], "NOT_REQUESTED")
        self.assertEqual(policy["task_id"], self.resolved["task_id"])
        self.assertEqual({p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}, before)
        self.grant_audit()
        result = self.policy()
        self.assertEqual(json.loads(result.stdout)["status"], "REQUIRED")

    def test_missing_or_corrupt_context_never_becomes_not_requested(self):
        context = Path(self.context)
        original = context.read_bytes()
        for content in (None, b"{}", b"not json"):
            with self.subTest(content=content):
                if content is None:
                    context.unlink(missing_ok=True)
                else:
                    context.write_bytes(content)
                self.assert_policy_error()
                result = self.gate()
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("UNVERIFIED", result.stdout)
                self.assertNotIn("NOT_REQUESTED", result.stdout)
        context.write_bytes(original)

    def test_invalid_build_binding_and_duplicate_rows_fail_closed(self):
        for change in ({"current_build": VERSION + "_build1002"}, {"builds": []},
                       {"builds": [{"build": BUILD}, {"build": BUILD}]}):
            old = json.loads(json.dumps(self.vn))
            self.vn.update(change)
            self.save()
            self.assert_policy_error()
            self.vn.clear()
            self.vn.update(old)
        self.save()

    def test_explicit_context_never_falls_back_to_valid_root(self):
        self.assert_policy_error("--execution-context", "missing-context.json")
        foreign = entry.resolve_context(self.root, "sprint-dev", version="V2.0.0", write_set=["app.py"])
        self.assert_policy_error("--execution-context", foreign["execution_context"])
        unrelated = entry.resolve_context(self.root, "sprint-dev", version=VERSION, write_set=["app.py"])
        self.assert_policy_error("--execution-context", unrelated["execution_context"])

    def test_compatibility_root_selection_without_new_pointer(self):
        # 真实旧格式：非确定 UUID 的根仅存在 execution_context 指针，不能靠 canonical 路径碰巧通过。
        legacy = entry.resolve_context(self.root, "sprint-autopilot", version=VERSION,
                                       authorization_source=self.source)
        Path(self.context).unlink()
        self.vn.pop("autopilot_root_context")
        self.vn["execution_context"] = legacy["execution_context"]
        self.save()
        result = self.policy()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        selected = json.loads(result.stdout)
        self.assertEqual(selected["status"], "NOT_REQUESTED")
        self.assertEqual(selected["task_id"], legacy["task_id"])

    def test_old_planning_pointer_does_not_supply_audit_authorization(self):
        planning = entry.resolve_context(self.root, "version", version=VERSION,
            authorization_source={"kind": "explicit-command", "request_id": "old-plan", "command": "/version"})
        self.vn["execution_context"] = planning["execution_context"]
        self.save()
        result = self.policy()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)["status"], "NOT_REQUESTED")
        Path(planning["execution_context"]).write_text("broken")
        self.assert_policy_error()

    def test_corrupt_baseline_or_selected_pointer_never_falls_back(self):
        for raw in ("{broken", "[]", "{}"):
            self.baseline.write_text(raw)
            self.assert_policy_error()
        for field in ("autopilot_root_context", "execution_context"):
            for value in ("missing.json", "", False):
                with self.subTest(field=field, value=value):
                    self.vn[field] = value
                    self.save()
                    self.assert_policy_error()
            self.vn[field] = self.context
        self.save()

    def test_custom_baseline_keeps_its_build_and_legacy_root_binding(self):
        legacy = entry.resolve_context(self.root, "sprint-autopilot", version=VERSION,
                                       authorization_source=self.source)
        self.vn.pop("autopilot_root_context")
        self.vn["execution_context"] = legacy["execution_context"]
        custom = self.root / "memory/custom-baseline.json"
        custom.write_text(json.dumps(self.data))
        # 默认 baseline 有不同的当前根；显式 baseline 必须按自身的持久指针选定。
        result = self.policy("--baseline", str(custom))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)["task_id"], legacy["task_id"])

    def test_explicit_stale_parent_chain_is_not_an_exemption(self):
        child = entry.fork_context(self.root, self.context, sprint="001", allowed_actions=["static"])
        result = self.policy("--execution-context", child["execution_context"])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.grant_audit()
        self.assert_policy_error("--execution-context", child["execution_context"])
        refreshed = entry.fork_context(self.root, self.context, sprint="001", allowed_actions=["static"])
        result = self.policy("--execution-context", refreshed["execution_context"])
        self.assertEqual(json.loads(result.stdout)["status"], "REQUIRED")

    def phase_gate(self):
        self.data["autopilot"] = {"target_version": VERSION}
        self.save()
        source = (SCRIPTS.parent / "flows/sprint-autopilot/phase-3-8.md").read_text()
        section = source.split("### 3.4", 1)[0]
        block = next(body for body in re.findall(r"```bash\n(.*?)```", section, re.S)
                     if "audit-policy" in body)
        block = textwrap.dedent(block).replace("{{AIDP_HOME}}", str(SCRIPTS.parent))
        return subprocess.run(["bash", "-c", block + '\nprintf "STATUS=%s SCALE=%s\\n" "$AUDIT_STATUS" "${AUDIT_SCALE:-}"'],
                              cwd=self.root, capture_output=True, text=True, timeout=30)

    def test_real_phase_fence_skips_scale_only_when_not_requested(self):
        result = self.phase_gate()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("STATUS=NOT_REQUESTED SCALE=", result.stdout)
        self.assertNotIn("needs_human", json.loads(self.baseline.read_text())["versions"][VERSION])
        self.grant_audit()
        self.vn["req_scale"] = {"tier": "S"}
        result = self.phase_gate()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("STATUS=REQUIRED SCALE=S", result.stdout)
        self.vn.pop("req_scale")
        result = self.phase_gate()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        frozen = json.loads(self.baseline.read_text())["versions"][VERSION]
        self.assertIn("missing-scale", frozen["needs_human_reason"])
        self.assertEqual(frozen["freeze_reason"], "audit-critical")
        self.assertNotIn("STATUS=", result.stdout)

    def test_real_phase_fence_rejects_missing_context_without_success_or_exemption(self):
        Path(self.context).unlink()
        result = self.phase_gate()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("UNVERIFIED", result.stdout)
        self.assertNotIn("NOT_REQUESTED", result.stdout)
        self.assertNotIn("STATUS=", result.stdout)

    def _test_child(self):
        baseline = self.root / "acceptance.json"
        baseline.write_text("{}")
        manifest = self.root / "plan.json"
        manifest.write_text(json.dumps({"version": VERSION, "build": BUILD, "commit": "a" * 40,
            "acceptance_baseline": {"path": "acceptance.json", "sha256": hashlib.sha256(baseline.read_bytes()).hexdigest()},
            "acceptance_tests": ["app.py"], "dependencies": [], "suites": [{"id": "fixture"}]}))
        return entry.fork_test_build(self.root, self.context, VERSION, BUILD, manifest=manifest)

    def test_test_child_cannot_hide_parent_audit_and_wrong_build_is_rejected(self):
        self.grant_audit()
        child = self._test_child()
        result = self.policy("--execution-context", child["execution_context"])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)["status"], "REQUIRED")
        old = entry.load_context(self.root, child["execution_context"])
        old["build_id"] = VERSION + "_build1000"
        entry._save(self.root, old)
        self.assert_policy_error("--execution-context", child["execution_context"])

    def test_delegated_old_build_can_close_without_advancing_new_build(self):
        self.grant_audit()
        child = self._test_child()
        self.report()
        newer = VERSION + "_build1002"
        self.vn["builds"][0]["push_commit"] = "a" * 40
        self.vn["builds"].append({"build": newer})
        self.vn["current_build"] = newer
        self.vn["run_state"] = {"next_phase": "3.2-dev", "next_sprint": "done"}
        self.save()
        result = self.policy("--execution-context", child["execution_context"])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)["status"], "REQUIRED")
        # 执行真实双路 final 消费者构造的 argv，确保 child 透传接入实际调用。
        flow = (SCRIPTS.parent / "flows/sprint-aiauto-test/phase-3-5.md").read_text()
        code = flow.split("<<'JOINT_FINAL'\n", 1)[1].split("\nJOINT_FINAL", 1)[0]
        call = next(node for node in ast.walk(ast.parse(code)) if isinstance(node, ast.Call)
                    and node.args and '"autopilot-ceremony-gate.py"' in ast.get_source_segment(code, node.args[0]))
        argv = eval(compile(ast.Expression(call.args[0]), "final-gate-argv", "eval"),
                    {"sys": sys, "script": SCRIPTS, "v": VERSION, "b": BUILD,
                     "execution_context": child["execution_context"], "has_browser": False, "notify": "0"})
        result = subprocess.run(argv, cwd=self.root, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("overall=pass", result.stdout)
        state = json.loads(self.baseline.read_text())["versions"][VERSION]
        self.assertEqual(state["run_state"]["next_phase"], "3.2-dev")
        # 未绑定 build 的开发根不能把任意旧记录当成当前调用；委派与部署提交也必须相符。
        self.assert_policy_error("--execution-context", self.context)
        self.vn["builds"][0]["push_commit"] = "b" * 40
        self.save()
        self.assert_policy_error("--execution-context", child["execution_context"])

    def recover_test_context(self):
        return self.run_script(GATE, 'test-context', '--repo-root', str(self.root),
                               '--version', VERSION, '--build', BUILD)

    def test_recover_existing_current_and_old_build_child_read_only(self):
        child = self._test_child()
        self.vn['builds'][0]['push_commit'] = 'a' * 40
        for build in (BUILD, VERSION + '_build1002'):
            self.vn['current_build'] = build
            if build != BUILD:
                self.vn['builds'].append({'build': build})
            self.save()
            before = {p: p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
            result = self.recover_test_context()
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(result.stdout.strip(), child['execution_context'])
            self.assertEqual({p: p.read_bytes() for p in self.root.rglob('*') if p.is_file()}, before)

    def test_recover_missing_child_never_creates_context_or_budget(self):
        self.vn['builds'][0]['push_commit'] = 'a' * 40
        self.save()
        before = {p: p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        result = self.recover_test_context()
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('UNVERIFIED', result.stderr)
        self.assertEqual({p: p.read_bytes() for p in self.root.rglob('*') if p.is_file()}, before)

    def test_recover_rejects_wrong_commit_or_stale_parent(self):
        self._test_child()
        self.vn['builds'][0]['push_commit'] = 'b' * 40
        self.save()
        result = self.recover_test_context()
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('部署提交', result.stderr)
        self.vn['builds'][0]['push_commit'] = 'a' * 40
        self.save()
        self.grant_audit()
        result = self.recover_test_context()
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('父任务策略已变化', result.stderr)
        refreshed = self._test_child()
        unrelated = entry.resolve_context(self.root, 'sprint-autopilot', version=VERSION,
                                          authorization_source=self.source)['context']
        broken = entry.load_context(self.root, refreshed['execution_context'])
        broken['parent_task_id'] = unrelated['task_id']
        broken['parent_identity_hash'] = entry.identity_hash(unrelated)
        entry._save(self.root, broken)
        result = self.recover_test_context()
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('直接父任务', result.stderr)

    def _flow_recovery(self, name, needle, official=True):
        self.data['autopilot'] = {'tick': {'aiauto-test': {'TARGET_VERSION': VERSION, 'BUILD': BUILD,
            'REPORT_ENABLED': '1' if official else '0', 'NOTIFY_ENABLED': '0', 'SKIP_REPORT': '0'}}}
        self.save()
        path = SCRIPTS.parent / 'flows/sprint-aiauto-test' / name
        block = next(textwrap.dedent(body) for body in re.findall(r'```bash\n(.*?)```', path.read_text(), re.S)
                     if needle in body)
        # 仅在目标调用之前截获变量；此前的真实 tick 读回和 child 恢复语句完整执行。
        block = block.replace(needle, 'printf "RECOVERED=%s\\n" "${EXECUTION_CONTEXT:-}"; exit 0\n' + needle, 1)
        block = block.replace('{{AIDP_HOME}}', str(SCRIPTS.parent))
        env = {k: v for k, v in os.environ.items() if k not in ('EXECUTION_CONTEXT', 'AIDP_EXECUTION_CONTEXT')}
        return subprocess.run(['bash', '-c', block], cwd=self.root, env=env,
                              capture_output=True, text=True, timeout=30)

    def test_all_gate_flows_restore_child_in_fresh_bash(self):
        child = self._test_child()
        self.vn['builds'][0]['push_commit'] = 'a' * 40
        # 3.2 在恢复 caller 前读取已生成的测试报告来决定是否有浏览器分支。
        test_data = self.root / f'docs/reports/{VERSION}/AI测试报告/data/{BUILD}.js'
        test_data.parent.mkdir(parents=True)
        test_data.write_text('window.__TEST_RUNS__.push({"cases": []});')
        for name, needle in (('phase-3-2.md', 'python3 {{AIDP_HOME}}/scripts/autopilot-ceremony-gate.py check'),
                             ('phase-3-3b.md', 'python3 {{AIDP_HOME}}/scripts/autopilot-ceremony-gate.py check'),
                             ('phase-3-5.md', 'python3 - "$TARGET_VERSION" "$BUILD"'),
                             ('phase-3-5.md', 'python3 "$GATE" check')):
            with self.subTest(flow=name, needle=needle):
                result = self._flow_recovery(name, needle)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn('RECOVERED=' + child['execution_context'], result.stdout)
                self.assertEqual(result.stderr, '', '恢复前置不得提前异常后仍假绿')

    def test_standalone_fresh_bash_does_not_require_a_version_child(self):
        result = self._flow_recovery('phase-3-5.md', 'python3 - "$TARGET_VERSION" "$BUILD"', official=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('RECOVERED=\n', result.stdout)


if __name__ == "__main__":
    unittest.main()
