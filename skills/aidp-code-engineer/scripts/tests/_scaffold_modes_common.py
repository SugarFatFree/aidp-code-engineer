#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""脚手架三模式回归的共享夹具：临时仓库调用、假 dsh、运行包断言。"""
import json
import shutil
import subprocess
import sys
import unittest

import _helpers as H
import scaffold as S
import scaffold_lib as L
import scaffold_marker
import runtime_layout

BUNDLE_VERSION = L.bundle_version()


def scaffold(root, *args, env=None):
    p = subprocess.run(
        [sys.executable, str(H.SCRIPTS / "scaffold.py"), str(root), "--json", *map(str, args)],
        capture_output=True, text=True, env=env or H.clean_env(), stdin=subprocess.DEVNULL)
    if p.returncode != 0:
        raise AssertionError(f"scaffold.py → exit {p.returncode}\n{p.stdout}\n{p.stderr}")
    return json.loads(p.stdout)


# 假 dsh：**带状态**的 CLI —— 新实现先探测（--version / plugin list）再决定是否 add，
# 一个「记下 argv 就退出」的哑桩已经不够用了。每次调用把 argv 追加进日志，便于断言「是否真的 add 过」。


FAKE_DSH_SH = """#!/bin/sh
argv="$*"
printf '%s\n' "$argv" >> "$DSH_TEST_LOG"
if [ "$1" = "--version" ]; then printf '0.1.5-rc.2\n'; exit 0; fi
case "$argv" in
  *"list --json"*)
      printf 'error: unexpected argument --json\n' >&2
      exit 2 ;;
  *"list"*)
      printf 'NAME                       VERSION   PROFILE\n'
      printf -- '-------------------------  --------  -------\n'
      # ⛔ 只用 shell 内建：用例把 PATH 收窄到只剩假 dsh，`cat` 这类外部命令根本不在
      if [ -f "$DSH_TEST_STATE" ]; then
        while IFS= read -r line; do printf '%s\n' "$line"; done < "$DSH_TEST_STATE"
      fi
      exit 0 ;;
  *" add "*)
      if [ "${DSH_TEST_EXIT:-0}" -ne 0 ]; then
        printf '%s\n' "${DSH_TEST_MESSAGE:-plugin install failed}" >&2
        exit "${DSH_TEST_EXIT}"
      fi
      if [ "${DSH_TEST_ADD_EFFECT:-install}" = "install" ]; then
        printf 'dsh-agent-extension@0.1.4  0.1.4  web\n' >> "$DSH_TEST_STATE"
      fi
      exit 0 ;;
esac
printf 'dsh: unknown command\n' >&2
exit 2
"""


def fake_dsh_env(root, exit_code=0, preinstalled=False, add_effect="install"):
    """隔离 DSH 调用；PATH 只暴露假 dsh 与真实 git。"""
    bindir = root.parent / ".test-bin"
    bindir.mkdir(exist_ok=True)
    log = root.parent / ".dsh-plugin-argv"
    state = root.parent / ".dsh-plugin-state"
    state.write_text("dsh-agent-extension@0.1.4  0.1.4  web\n" if preinstalled else "",
                     encoding="utf-8")
    dsh = bindir / "dsh"
    dsh.write_text(FAKE_DSH_SH, encoding="utf-8")
    dsh.chmod(0o755)
    git = shutil.which("git")
    if not git:
        raise AssertionError("测试环境缺 git")
    if not (bindir / "git").exists():
        (bindir / "git").symlink_to(git)
    env = H.clean_env()
    env["PATH"] = str(bindir)
    env["DSH_TEST_LOG"] = str(log)
    env["DSH_TEST_STATE"] = str(state)
    env["DSH_TEST_EXIT"] = str(exit_code)
    env["DSH_TEST_ADD_EFFECT"] = add_effect
    return env, log


def dsh_calls(log):
    return [line for line in log.read_text(encoding="utf-8").splitlines() if line] \
        if log.is_file() else []


def dsh_add_calls(log):
    return [c for c in dsh_calls(log) if " add " in f" {c} "]


def missing_dsh_env(root):
    bindir = root.parent / ".test-bin-missing"
    bindir.mkdir(exist_ok=True)
    git = shutil.which("git")
    if not git:
        raise AssertionError("测试环境缺 git")
    (bindir / "git").symlink_to(git)
    env = H.clean_env()
    env["PATH"] = str(bindir)
    return env


def agent_sync_check(root):
    runtime = root / ".agents"
    if not runtime.is_dir():
        runtime = root / ".claude"
    p = subprocess.run([sys.executable, str(runtime / "scripts/agent_sync.py"),
                        "--root", str(root), "--check"],
                       capture_output=True, text=True, env=H.clean_env())
    return p.returncode, p.stdout


def _runtime_source_for(_root):
    """测试里渲染运行包所用的真源（与 scaffold 同一口径）。"""
    import scaffold as _s
    return _s._runtime_source()


def assert_no_runtime(case, root, home, allow=()):
    """回滚 / 未安装时的正确断言：**运行包不存在**，而不是"整个目录不存在"。

    ⛔ 运行根降层后就是 `.claude` / `.agents` 本身 —— 它们是 Agent 标记目录，
    往往由项目（或夹具）先建好，回滚绝不该把它删掉。真正该断言的是：
    受管 manifest 不在、且我们铺的受管目录一个都没剩下。
    """
    import runtime_layout as _rl
    base = root / home
    case.assertFalse((base / _rl.RUNTIME_MANIFEST).exists(), f"{home} 仍有运行包 manifest")
    left = []
    for name in _rl.RUNTIME_DIRS:
        directory = base / name
        if not directory.is_dir():
            continue
        # `skills/` 里可能只剩**安装器自身** —— 它按 RUNTIME_EXCLUDES 就不属于运行包，
        # 与"运行包是否装上"无关，不该让这条断言判红。
        # `allow` 收用例明确要求**保留**的用户文件：回滚保住用户数据是对的，
        # 不能被"没装上运行包"这条断言当成残留判红。
        rest = sorted(x.name for x in directory.iterdir()
                      if x.name != L.SKILL_NAME and x.name not in allow)
        # 空目录不算残留：用户自己建的容器目录（或 allow 掉内容后剩下的空壳）本就该留着。
        if rest:
            left.append(f"{name}({'、'.join(rest)})")
    case.assertEqual(left, [], f"{home} 残留受管内容：{left}")


def legacy_tree(root):
    """旧 `.aidp/` 布局（命令 + 参考 + 版本标记），供 migrate / 可选规则刷新共用。"""
    command = root / ".aidp/commands/sprint-dev.md"
    command.parent.mkdir(parents=True)
    command.write_text("旧命令正文\n", encoding="utf-8")
    extra = root / ".aidp/reference/team-notes.md"
    extra.parent.mkdir(parents=True)
    extra.write_text("团队自定义内容\n", encoding="utf-8")
    scaffold_marker.write_version(root, BUNDLE_VERSION)
    return command, extra
