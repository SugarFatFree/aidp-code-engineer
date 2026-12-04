#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""agent_env.py + agent_sync.py 多 Agent 装配单测（stdlib only，临时 git 仓库）。

覆盖：
  · agent_env：AIDP_AGENT > 标记目录 > 默认；别名归一；memory-file 判定（薄壳识别）；CLI detect / memory-file / --self-check
  · agent_sync：Claude Code / Codex / DeepSeek Harness 三种入口装配（SKILL 目录、命令入口 / 包装 SKILL、Stop hook）
  · 记忆文件形态统一：无论哪些 Agent，正文恒在 AGENTS.md、CLAUDE.md 恒为 @AGENTS.md 薄壳（含仅 Claude）；旧形态正文搬迁 ⛔ 不丢
  · 幂等（二次运行零动作）、--check 漂移 exit 1 且不写盘、源删除后清理自生成入口但不碰用户自有 SKILL
  · managed-copy、未知 Agent / 无运行包 → exit 2、非法 hooks JSON 拒绝覆盖、--self-check

直接跑：`python3 .aidp/scripts/tests/test_agent_sync.py`
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
sys.path.insert(0, SCRIPTS)
ENV_PY = os.path.join(SCRIPTS, "agent_env.py")
SYNC_PY = os.path.join(SCRIPTS, "agent_sync.py")
REPO = Path(SCRIPTS).resolve().parents[1]

import agent_env as AE  # noqa: E402
import agent_sync as AS  # noqa: E402

_passed = _failed = 0
# hook 命令前缀：环境变量 UTF-8 + 运行时解释器探测 + -X utf8。探测行为由下方 shell 实跑用例按真实命令验证，
# 这里只断言前缀拼装结构（探测细节变更不必同步改字面量）。
PY_LAUNCHER = AS.HOOK_PYTHON_ENV + AS.HOOK_PYTHON + AS.HOOK_PYTHON_FLAGS
LEGACY_PY_LAUNCHER = '"$(command -v python3 || command -v python)"'   # 旧写法：升级时须原地改写
os.environ.pop("AIDP_AGENT", None)


def check(name, cond):
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  ✅ {name}")
    else:
        _failed += 1
        print(f"  ❌ FAIL: {name}")


def _clean_env(**extra):
    env = {k: v for k, v in os.environ.items() if k != "AIDP_AGENT"}
    env.update(extra)
    return env


def _run(script, *args, root=None, **env_extra):
    if ("--root" in args and "AIDP_HOME" not in env_extra
            and Path(script).resolve() == Path(SYNC_PY).resolve()):
        project = Path(args[args.index("--root") + 1]).resolve()
        env_extra.update(AIDP_PROJECT_ROOT=str(project), AIDP_HOME=str(project / ".aidp"))
    cp = subprocess.run([sys.executable, script, *args], cwd=str(root) if root else None,
                        capture_output=True, text=True, env=_clean_env(**env_extra), timeout=60)
    try:
        out = json.loads(cp.stdout.strip().splitlines()[-1]) if cp.stdout.strip() else {}
    except ValueError:
        out = {}
    return cp.returncode, out, cp.stdout, cp.stderr


BODY = "# demo-app 项目记忆\n\n## 核心约定\n\n1. **示例约定**：alice 维护。\n"


def _mkrepo(markers=(), claude_md=BODY, agents_md=None, hook=True, pretool=False, prompt=False):
    root = Path(tempfile.mkdtemp()) / "demo-app"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], capture_output=True)
    (root / ".aidp/skills/demo-skill").mkdir(parents=True)
    (root / ".aidp/skills/demo-skill/SKILL.md").write_text(
        "---\nname: demo-skill\ndescription: 示例\n---\n# demo\n", encoding="utf-8")
    (root / ".aidp/skills/not-a-skill").mkdir()  # 无 SKILL.md → 不装配
    (root / ".aidp/plugins").mkdir()
    (root / ".aidp/scripts").mkdir()
    (root / ".aidp/commands").mkdir(parents=True)
    (root / ".aidp/commands/sprint-dev.md").write_text(
        '---\ndescription: 执行 "Sprint" 开发\nargument-hint: "<需求描述>"\n---\n# /sprint-dev\n\n参数：$ARGUMENTS\n',
        encoding="utf-8")
    (root / ".aidp/commands/version.md").write_text("# /version — 版本规划\n\n正文\n", encoding="utf-8")
    (root / ".aidp/commands/README.md").write_text("# 命令索引\n", encoding="utf-8")
    if hook:
        (root / ".aidp/hooks").mkdir(parents=True)
        (root / AS.STOP_GUARD_REL).write_text("# stop guard\n", encoding="utf-8")
        if pretool:
            (root / ".aidp/hooks/pretool-guard.py").write_text("# pretool guard\n", encoding="utf-8")
        if prompt:
            (root / ".aidp/hooks/request-id-inject.py").write_text("# request id inject\n", encoding="utf-8")
    for m in markers:
        (root / m).mkdir(exist_ok=True)
    if claude_md is not None:
        (root / "CLAUDE.md").write_text(claude_md, encoding="utf-8")
    if agents_md is not None:
        (root / "AGENTS.md").write_text(agents_md, encoding="utf-8")
    return root


def _move_source_into_runtime(root, runtime_rel):
    source = root / ".aidp"
    runtime = root / runtime_rel
    runtime.mkdir(parents=True, exist_ok=True)
    # ⛔ 搬**内容**而不是搬目录：运行根降层后 `runtime` 就是 `.claude` / `.agents`，
    #    而它作为 Agent 标记目录往往已存在 —— `shutil.move(dir, existing_dir)` 会把整个
    #    `.aidp` 塞进去变成 `.claude/.aidp`，夹具静默建错形态。
    for item in sorted(source.iterdir()):
        shutil.move(str(item), str(runtime / item.name))
    source.rmdir()
    scripts = runtime / "scripts"
    scripts.mkdir(exist_ok=True)
    for name in ("agent_sync.py", "agent_env.py", "aidp_runtime.py", "PYTHON_MIN_VERSION"):
        candidate = Path(SCRIPTS) / name
        if candidate.is_file():
            shutil.copy2(candidate, scripts / name)
    return runtime


def _add_browser_plugin(root):
    plugin = root / ".aidp/plugins/chrome-devtools-mcp"
    (plugin / ".claude-plugin").mkdir(parents=True)
    (plugin / ".claude-plugin/plugin.json").write_text(json.dumps(
        {"name": "chrome-devtools-mcp", "version": "1.6.0", "description": "浏览器",
         "mcpServers": {"chrome-devtools": {
             "command": "npx", "args": ["chrome-devtools-mcp@1.6.0"]}}}),
        encoding="utf-8")
    (plugin / ".claude-plugin/marketplace.json").write_text(json.dumps(
        {"name": "chrome-devtools-plugins",
         "plugins": [{"name": "chrome-devtools-mcp", "source": "./"}]}), encoding="utf-8")
    (plugin / "skills/chrome-devtools/references").mkdir(parents=True)
    (plugin / "skills/chrome-devtools/SKILL.md").write_text(
        "---\nname: chrome-devtools\ndescription: 浏览器调试\n---\n", encoding="utf-8")
    (plugin / "skills/chrome-devtools/references/usage.md").write_text(
        "# usage\n\n完整参考内容\n", encoding="utf-8")
    return plugin


def _rm(root):
    shutil.rmtree(root.parent, ignore_errors=True)


def _read(p):
    try:
        return Path(p).read_text(encoding="utf-8")
    except OSError:
        return ""


# ── agent_env ────────────────────────────────────────────────────────────────
def test_agent_env():
    print("【agent_env：Agent 检测 + 记忆文件落点】")
    root = _mkrepo(claude_md=None)
    try:
        check("无标记 → 默认 claude", AE.detect_agents_detail(str(root)) == {"agents": ["claude"], "source": "default"})
        check("仅 claude、无任何记忆文件 → AGENTS.md（形态统一，与 Agent 组合无关）", AE.memory_file(str(root)) == "AGENTS.md")
        (root / ".claude").mkdir()
        check("仅 .claude/ → claude / markers", AE.detect_agents_detail(str(root)) == {"agents": ["claude"], "source": "markers"})
        (root / ".dsh").mkdir()
        (root / ".codex").mkdir()
        check("三标记 → 顺序 codex,dsh,claude", AE.detect_agents(str(root)) == ["codex", "dsh", "claude"])
        check("含非 claude → AGENTS.md", AE.memory_file(str(root)) == "AGENTS.md")
        os.environ["AIDP_AGENT"] = "claude"
        try:
            check("AIDP_AGENT 优先于标记", AE.detect_agents_detail(str(root)) == {"agents": ["claude"], "source": "env"})
            check("AIDP_AGENT=claude → 仍 AGENTS.md", AE.memory_file(str(root)) == "AGENTS.md")
            os.environ["AIDP_AGENT"] = " Claude-Code , deepseek-harness, openai-codex, claude "
            check("别名归一 + 去重保序", AE.detect_agents(str(root)) == ["claude", "dsh", "codex"])
            os.environ["AIDP_AGENT"] = " , "
            check("AIDP_AGENT 仅分隔符 → 回落标记目录", AE.detect_agents_detail(str(root))["source"] == "markers")
            os.environ["AIDP_AGENT"] = "claude"
            (root / "AGENTS.md").write_text(BODY, encoding="utf-8")
            (root / "CLAUDE.md").write_text("# 薄壳\n<!-- 说明 -->\n\n@AGENTS.md\n", encoding="utf-8")
            check("★ CLAUDE.md 为 @AGENTS.md 薄壳 → AGENTS.md（即便只有 claude）", AE.memory_file(str(root)) == "AGENTS.md")
            check("memory_file_path 拼完整路径", AE.memory_file_path(str(root)) == os.path.join(str(root), "AGENTS.md"))
            (root / "CLAUDE.md").write_text("@./AGENTS.md\n", encoding="utf-8")
            check("薄壳写法 @./AGENTS.md 同样识别", AE.is_thin_shell(str(root / "CLAUDE.md")))
            (root / "CLAUDE.md").write_text("@AGENTS.md\n额外正文\n", encoding="utf-8")
            check("导入行 + 正文 → 非薄壳，但 AGENTS.md 有正文 → 仍 AGENTS.md", not AE.is_thin_shell(str(root / "CLAUDE.md"))
                  and AE.memory_file(str(root)) == "AGENTS.md")
            (root / "AGENTS.md").unlink()
            check("★ 旧项目：AGENTS.md 无正文、CLAUDE.md 有非薄壳正文 → CLAUDE.md（兜底，待迁移）",
                  AE.memory_file(str(root)) == "CLAUDE.md")
            (root / "AGENTS.md").write_text(BODY, encoding="utf-8")
            (root / "CLAUDE.md").write_text("# 只有标题\n", encoding="utf-8")
            check("无导入行 → 非薄壳", not AE.is_thin_shell(str(root / "CLAUDE.md")))
            check("文件不存在 → 非薄壳", not AE.is_thin_shell(str(root / "nope.md")))
        finally:
            os.environ.pop("AIDP_AGENT", None)

        rc, out, _, _ = _run(ENV_PY, "detect", "--root", str(root))
        check("CLI detect → JSON agents/source", rc == 0 and out == {"agents": ["codex", "dsh", "claude"], "source": "markers"})
        rc, out, _, _ = _run(ENV_PY, "memory-file", "--root", str(root), AIDP_AGENT="claude")
        check("CLI memory-file → memory_file/agents/source",
              rc == 0 and out.get("memory_file") == "AGENTS.md" and out.get("source") == "env")
        rc, _, _, _ = _run(ENV_PY)
        check("CLI 缺子命令 → 2", rc == 2)
        rc, _, stdout, _ = _run(ENV_PY, "--self-check")
        check("agent_env --self-check 通过", rc == 0 and "FAIL" not in stdout)
    finally:
        _rm(root)


# ── agent_sync：三种 Agent 装配 ───────────────────────────────────────────────
def test_sync_all_agents_managed_copy():
    print("【agent_sync：Claude Code + Codex + DeepSeek Harness 同时装配（managed-copy）】")
    root = _mkrepo(markers=(".claude", ".codex", ".dsh"))
    try:
        rc, preview, _, _ = _run(SYNC_PY, "--root", str(root), "--check")
        check("只读预览不宣称已写文件或实测激活",
              rc == 1 and preview.get("applied") is False
              and len(preview.get("hook_activation", [])) == 3
              and all("files-written" not in row["status"] and row.get("runtime_verified") is False
                      for row in preview["hook_activation"]))
        check("只读预览不生成 hook 文件", not (root / '.dsh/hooks.json').exists())
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root))
        check("首次装配 exit 0 且有动作", rc == 0 and out.get("drift") is True and out.get("applied") is True)
        check("未传 --agents → 按标记检测三种", sorted(out.get("agents", [])) == ["claude", "codex", "dsh"])
        activation = {row["agent"]: row["status"] for row in out.get("hook_activation", [])}
        check("★ 安装输出机器可见：DSH 写文件但标注 NOT-ACTIVATED（文件生成≠hook已启用）",
              "NOT-ACTIVATED" in activation.get("dsh", "") and set(activation) == {"claude", "codex", "dsh"})

        # 记忆文件搬迁
        check("★ 正文搬进 AGENTS.md（一字不丢）", _read(root / "AGENTS.md") == BODY)
        check("★ CLAUDE.md 变为 @AGENTS.md 薄壳", _read(root / "CLAUDE.md") == AS.SHELL_BODY
              and AE.is_thin_shell(str(root / "CLAUDE.md")))
        check("搬迁后 memory_file → AGENTS.md", AE.memory_file(str(root)) == "AGENTS.md")

        # Claude Code
        sk = root / ".claude/skills/demo-skill"
        check("Claude：.claude/skills/demo-skill 为 managed-copy",
              sk.is_dir() and not sk.is_symlink() and (sk / "SKILL.md").is_file())
        check("无 SKILL.md 的目录不装配", not (root / ".claude/skills/not-a-skill").exists())
        cmd = root / ".claude/commands/sprint-dev.md"
        check("Claude：.claude/commands/*.md 为 managed-copy",
              cmd.is_file() and not cmd.is_symlink() and "Sprint" in _read(cmd))
        check("Claude：README.md 不作为命令", not (root / ".claude/commands/README.md").exists())
        check("Claude：不生成命令包装 SKILL", not (root / ".claude/skills/sprint-dev").exists())
        st = json.loads(_read(root / ".claude/settings.json"))
        cmds = [h["command"] for g in st["hooks"]["Stop"] for h in g["hooks"]]
        check("Claude：settings.json Stop hook 用 $CLAUDE_PROJECT_DIR",
              cmds == [PY_LAUNCHER + ' "$CLAUDE_PROJECT_DIR/.claude/hooks/autopilot-stop-guard.py"'])

        # Codex
        shared_skill = root / ".agents/skills/demo-skill"
        check("Codex：公共 SKILL 在 .agents/skills 且为 managed-copy",
              shared_skill.is_dir() and not shared_skill.is_symlink())
        codex_cmd = root / ".codex/skills/aidp/sprint-dev/SKILL.md"
        codex_text = _read(codex_cmd)
        check("Codex：每条命令生成独立 SKILL", codex_cmd.is_file())
        check("Codex：命令 SKILL 保留参数正文", "$ARGUMENTS" in codex_text)
        check("Codex：命令 SKILL frontmatter name 正确", codex_text.startswith("---\nname: sprint-dev\n"))
        check("Codex：显式调用策略在 agents/openai.yaml",
              "allow_implicit_invocation: false" in
              _read(root / ".codex/skills/aidp/sprint-dev/agents/openai.yaml"))
        check("Codex：README 不生成命令 SKILL", not (root / ".codex/skills/aidp/README").exists())
        check("公共 SKILL 不再暴露 aidp-cmd", not (root / ".agents/skills/aidp-cmd").exists())
        check("真源不再生成 aidp-cmd", not (root / ".aidp/skills/aidp-cmd").exists())
        hk = json.loads(_read(root / ".codex/hooks.json"))
        check("Codex：hooks.json Stop hook 带 --agent codex",
              hk["hooks"]["Stop"][0]["hooks"][0]["command"].endswith("--agent codex"))
        check("Codex：config.toml 开启 codex_hooks", "[features]\ncodex_hooks = true" in _read(root / ".codex/config.toml"))

        # DeepSeek Harness
        dsh_command = root / ".dsh/commands/sprint-dev.md"
        check("DSH：命令以 managed-copy 生成到 .dsh/commands",
              dsh_command.is_file() and not dsh_command.is_symlink()
              and "$ARGUMENTS" in _read(dsh_command))
        check("DSH：README 不作为命令", not (root / ".dsh/commands/README.md").exists())
        check("DSH：不再生成专属 .dsh/skills", not (root / ".dsh/skills").exists())
        gi = _read(root / ".gitignore")
        check("★ 生成入口登记进 .gitignore 托管块",
              AS.GITIGNORE_BEGIN in gi and "/.claude/commands/sprint-dev.md" in gi
              and "/.claude/skills/demo-skill" in gi
              and "/.codex/skills/aidp/sprint-dev" in gi
              and "/.dsh/commands/sprint-dev.md" in gi)
        hk = json.loads(_read(root / ".dsh/hooks.json"))
        check("DSH：hooks.json Stop hook 带 --agent dsh",
              hk["hooks"]["Stop"][0]["hooks"][0]["command"].endswith("--agent dsh"))

        # 幂等 + --check
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root))
        check("★ 二次运行幂等：仅保留模式归一化信息", rc == 0
              and not any(action.get("op") not in (None, "normalized")
                          for action in out.get("actions", []))
              and out.get("drift") is False)
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--check")
        check("--check 一致 → exit 0", rc == 0 and out.get("applied") is False)

        # 漂移：删除一个入口 + 用户改坏 hooks 命令 + 新增命令
        os.unlink(root / ".claude/commands/sprint-dev.md")
        (root / ".aidp/commands/release.md").write_text("# /release — 发布\n", encoding="utf-8")
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--check")
        paths = {a["path"] for a in out.get("actions", [])}
        check("★ --check 检出漂移 → exit 1", rc == 1 and out.get("drift") is True)
        check("漂移明细含缺失入口与三 Agent 新增命令",
              ".claude/commands/sprint-dev.md" in paths
              and ".claude/commands/release.md" in paths
              and ".codex/skills/aidp/release/SKILL.md" in paths
              and ".dsh/commands/release.md" in paths)
        check("--check 不写盘", not (root / ".claude/commands/sprint-dev.md").exists()
              and not (root / ".codex/skills/aidp/release/SKILL.md").exists()
              and not (root / ".dsh/commands/release.md").exists())
        rc, _, _, err = _run(SYNC_PY, "--root", str(root), "--human")
        check("修复后再 --check 一致", _run(SYNC_PY, "--root", str(root), "--check")[0] == 0 and rc == 0)
        check("--human 输出动作摘要到 stderr", "copy" in err or "write" in err or "normalized" in err)

        # 源删除 → 清理自生成入口；用户自有 SKILL 不动
        (root / ".agents/skills/my-own").mkdir()
        (root / ".agents/skills/my-own/SKILL.md").write_text("---\nname: my-own\n---\n", encoding="utf-8")
        (root / ".aidp/commands/release.md").unlink()
        shutil.rmtree(root / ".aidp/skills/demo-skill")
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root))
        removes = {a["path"] for a in out.get("actions", []) if a["op"] == "remove"}
        check("★ 源已删 → 清理三 Agent 命令与公共 SKILL 入口",
              {".claude/commands/release.md", ".claude/skills/demo-skill", ".agents/skills/demo-skill",
               ".codex/skills/aidp/release", ".dsh/commands/release.md"} <= removes)
        check("★ 用户自有 SKILL 不被清理", (root / ".agents/skills/my-own/SKILL.md").is_file())
        gi = _read(root / ".gitignore")
        check("★ 源删除后 .gitignore 托管块同步移除、用户 SKILL 不被忽略",
              "/.claude/commands/release.md" not in gi and "my-own" not in gi)
    finally:
        _rm(root)


def test_memory_migration_shapes():
    print("【记忆文件形态切换：⛔ 绝不丢正文】")
    # 仅 Claude：正文在 CLAUDE.md → 不动
    root = _mkrepo(markers=(".claude",))
    try:
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude")
        check("★ 仅 claude + 正文在 CLAUDE.md → 正文搬进 AGENTS.md、CLAUDE.md 成薄壳（形态统一）",
              rc == 0 and _read(root / "AGENTS.md") == BODY and _read(root / "CLAUDE.md") == AS.SHELL_BODY)
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude", "--check")
        check("搬迁后二次 --check 幂等", rc == 0 and out.get("actions") == [])
        check("仅 claude → 不生成 .agents / .dsh", not (root / ".agents").exists() and not (root / ".dsh/skills").exists())
    finally:
        _rm(root)

    # 仅 Claude：正文已在 AGENTS.md，CLAUDE.md 缺失 → CLAUDE.md 做薄壳
    root = _mkrepo(markers=(".claude",), claude_md=None, agents_md=BODY)
    try:
        _run(SYNC_PY, "--root", str(root), "--agents", "claude")
        check("仅 claude + 正文在 AGENTS.md → 补 CLAUDE.md 薄壳、正文不复制",
              _read(root / "CLAUDE.md") == AS.SHELL_BODY and _read(root / "AGENTS.md") == BODY)
    finally:
        _rm(root)

    # 仅 Codex：正文在 CLAUDE.md → 搬到 AGENTS.md，CLAUDE.md 转薄壳（形态统一，之后加 Claude Code 无需迁移）
    root = _mkrepo(markers=(".codex",))
    try:
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "codex")
        check("★ 仅 codex + 正文在 CLAUDE.md → 复制到 AGENTS.md",
              rc == 0 and _read(root / "AGENTS.md") == BODY)
        check("★ 仅 codex → CLAUDE.md 同样转薄壳（形态统一；原正文已一字不差在 AGENTS.md，不丢）",
              _read(root / "CLAUDE.md") == AS.SHELL_BODY and _read(root / "AGENTS.md") == BODY)
        check("仅 codex → 不生成 .claude / .dsh 入口",
              not (root / ".claude/skills").exists() and not (root / ".dsh/commands").exists())
        codex_text = _read(root / ".codex/skills/aidp/sprint-dev/SKILL.md")
        check("仅 codex → 公共 SKILL + 可执行原生命令 SKILL",
              (root / ".agents/skills/demo-skill").exists()
              and codex_text.startswith("---\nname: sprint-dev\n")
              and "$ARGUMENTS" in codex_text
              and "allow_implicit_invocation: false" in
              _read(root / ".codex/skills/aidp/sprint-dev/agents/openai.yaml"))
        rc, _, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "codex", "--check")
        check("仅 codex 二次 --check 一致", rc == 0)
    finally:
        _rm(root)

    # 两份相同正文 + 并存 → 可安全归一为单一正文。
    root = _mkrepo(markers=(".claude", ".dsh"), agents_md=BODY)
    try:
        rc, _, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude,dsh")
        check("两份相同正文 → AGENTS.md 保持，CLAUDE.md 成薄壳",
              rc == 0 and _read(root / "AGENTS.md") == BODY
              and _read(root / "CLAUDE.md") == AS.SHELL_BODY)
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude,dsh", "--check")
        check("相同正文归一后二次同步幂等", rc == 0 and out.get("actions") == [])
    finally:
        _rm(root)

    # 反向：先并存（CLAUDE.md 薄壳）→ 切回仅 claude：正文仍在 AGENTS.md，薄壳保持
    root = _mkrepo(markers=(".claude",), claude_md=AS.SHELL_BODY, agents_md=BODY)
    try:
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude")
        check("切回仅 claude：薄壳 + AGENTS.md 正文保持，无记忆文件写动作",
              rc == 0 and _read(root / "CLAUDE.md") == AS.SHELL_BODY and _read(root / "AGENTS.md") == BODY
              and not any(a["path"] in ("CLAUDE.md", "AGENTS.md") for a in out.get("actions", [])))
    finally:
        _rm(root)


def test_copy_mode_and_errors():
    print("【--mode copy / 参数错误 / hooks 合并】")
    root = _mkrepo(markers=(".claude", ".codex", ".dsh"))
    try:
        (root / ".aidp/skills/demo-skill/__pycache__").mkdir()
        (root / ".aidp/skills/demo-skill/__pycache__/x.pyc").write_bytes(b"\0")
        # 预置用户已有的 hooks / config，验证合并而非覆盖
        (root / ".claude/settings.json").write_text(json.dumps({
            "permissions": {"allow": ["Bash(git status)"]},
            "hooks": {"Stop": [{"hooks": [{"type": "command", "command": f"python3 {AS.STOP_GUARD_REL}"}]}]}}),
            encoding="utf-8")
        (root / ".codex/config.toml").write_text('model = "demo"\n\n[features]\nother = 1\n', encoding="utf-8")
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--mode", "copy")
        sk = root / ".claude/skills/demo-skill"
        check("copy 模式：目录为真实副本（非链接）", rc == 0 and sk.is_dir() and not sk.is_symlink()
              and (sk / "SKILL.md").is_file())
        check("copy 模式忽略 __pycache__", not (sk / "__pycache__").exists())
        cmd = root / ".claude/commands/sprint-dev.md"
        check("copy 模式：Claude 命令文件为副本", cmd.is_file() and not cmd.is_symlink())
        codex_cmd = root / ".codex/skills/aidp/sprint-dev/SKILL.md"
        check("copy 模式：Codex 命令 SKILL 为生成文件",
              codex_cmd.is_file() and not codex_cmd.is_symlink() and "$ARGUMENTS" in _read(codex_cmd))
        dsh_cmd = root / ".dsh/commands/sprint-dev.md"
        check("copy 模式：DSH 命令文件为真实副本",
              dsh_cmd.is_file() and not dsh_cmd.is_symlink()
              and _read(dsh_cmd) == _read(root / ".aidp/commands/sprint-dev.md"))
        st = json.loads(_read(root / ".claude/settings.json"))
        stop = st["hooks"]["Stop"]
        check("★ hooks 合并：保留用户其他配置，就地更新已有 stop guard 条目（不重复追加）",
              st["permissions"]["allow"] == ["Bash(git status)"] and len(stop) == 1
              and stop[0]["hooks"][0]["command"]
              == PY_LAUNCHER + ' "$CLAUDE_PROJECT_DIR/.claude/hooks/autopilot-stop-guard.py"')
        toml = _read(root / ".codex/config.toml")
        check("config.toml 已有 [features] → 插入 codex_hooks，保留原内容",
              'model = "demo"' in toml and "other = 1" in toml and toml.count("[features]") == 1
              and "codex_hooks = true" in toml)
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--mode", "copy", "--check")
        check("copy 模式幂等", rc == 0 and out.get("actions") == [])
        (root / ".aidp/skills/demo-skill/SKILL.md").write_text("---\nname: demo-skill\ndescription: 改了\n---\n",
                                                               encoding="utf-8")
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--mode", "copy", "--check")
        check("★ copy 模式源内容变更 → --check 漂移 exit 1", rc == 1
              and any(a["path"] == ".claude/skills/demo-skill" for a in out.get("actions", [])))
        _run(SYNC_PY, "--root", str(root), "--mode", "copy")
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--mode", "link", "--check")
        check("显式 link 参数规范化为 managed-copy 且不制造模式漂移",
              rc == 0 and out.get("drift") is False
              and any(action.get("action") == "normalized"
                      and action.get("from") == "link"
                      and action.get("to") == "managed-copy"
                      for action in out.get("actions", [])))
    finally:
        _rm(root)

    root = _mkrepo(markers=(".claude",))
    try:
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude,cursor")
        check("未知 Agent → exit 2 + error", rc == 2 and "cursor" in out.get("error", ""))
        (root / ".claude/settings.json").write_text("{not json", encoding="utf-8")
        cp = subprocess.run([sys.executable, SYNC_PY, "--root", str(root), "--agents", "claude"],
                            capture_output=True, text=True, env=_clean_env(), timeout=60)
        check("★ settings.json 非法 JSON → 拒绝覆盖（非零退出、原文件不变）",
              cp.returncode != 0 and _read(root / ".claude/settings.json") == "{not json")
    finally:
        _rm(root)

    root = _mkrepo(markers=(".claude",), hook=False)
    try:
        rc, _, _, _ = _run(SYNC_PY, "--root", str(root))
        check("无 stop guard 脚本 → 不写 hooks", rc == 0 and not (root / ".claude/settings.json").exists())
    finally:
        _rm(root)

    empty = Path(tempfile.mkdtemp())
    try:
        rc, out, _, _ = _run(SYNC_PY, "--root", str(empty))
        check("无任何 AIDP 运行包 → exit 2", rc == 2 and "error" in out)
    finally:
        shutil.rmtree(empty, ignore_errors=True)

    # AIDP_AGENT 环境变量驱动检测
    root = _mkrepo()
    try:
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), AIDP_AGENT="dsh")
        dsh_cmd = root / ".dsh/commands/sprint-dev.md"
        check("AIDP_AGENT=dsh → 公共 SKILL + 可执行原生命令", rc == 0 and out.get("agents") == ["dsh"]
              and (root / ".agents/skills/demo-skill").exists()
              and dsh_cmd.is_file() and not dsh_cmd.is_symlink()
              and "$ARGUMENTS" in _read(dsh_cmd)
              and not (root / ".dsh/skills").exists()
              and not (root / ".claude/skills").exists()
              and not (root / ".codex/skills/aidp").exists())
    finally:
        _rm(root)

    # Agent 切换：清理自生成命令入口，保留 Codex 命令目录内用户内容
    root = _mkrepo(markers=(".claude", ".codex", ".dsh"))
    try:
        _run(SYNC_PY, "--root", str(root), "--agents", "claude,codex,dsh")
        check("切换前已生成 Codex/DSH 原生命令入口",
              (root / ".codex/skills/aidp/sprint-dev/SKILL.md").is_file()
              and (root / ".dsh/commands/sprint-dev.md").exists())
        own = root / ".codex/skills/aidp/my-own/SKILL.md"
        own.parent.mkdir(parents=True, exist_ok=True)
        own.write_text("---\nname: my-own\ndescription: user\n---\n", encoding="utf-8")
        _run(SYNC_PY, "--root", str(root), "--agents", "claude")
        check("切换为 Claude-only → 清理 DSH 生成命令",
              not (root / ".dsh/commands/sprint-dev.md").exists())
        check("切换为 Claude-only → 清理 Codex 生成命令",
              not (root / ".codex/skills/aidp/sprint-dev").exists())
        check("切换 Agent → 保留 Codex 命令目录内用户自有内容", own.is_file())
    finally:
        _rm(root)

    # 命令与 SKILL 同名 → 拒绝装配（命令与 SKILL 在源头必须分离）
    root = _mkrepo(markers=(".codex",))
    try:
        (root / ".aidp/skills/sprint-dev").mkdir(parents=True)
        (root / ".aidp/skills/sprint-dev/SKILL.md").write_text("---\nname: sprint-dev\n---\n", encoding="utf-8")
        rc, out, stdout, stderr = _run(SYNC_PY, "--root", str(root))
        check("★ 命令与 SKILL 同名 → 非 0 退出并提示冲突",
              rc != 0 and "冲突" in (out.get("error", "") + stdout + stderr))
        check("冲突时不生成任何原生命令入口",
              not (root / ".codex/skills/aidp/sprint-dev").exists()
              and not (root / ".dsh/commands/sprint-dev.md").exists())
    finally:
        _rm(root)

    # 旧 Codex 命令根若是外部 symlink，保守保留且绝不遍历目标
    root = _mkrepo(markers=(".codex",))
    external = Path(tempfile.mkdtemp())
    try:
        generated = external / "generated-command"
        generated.mkdir()
        (generated / AS.GENERATED_FILE).write_text("native-command\n", encoding="utf-8")
        sentinel = external / "sentinel.txt"
        sentinel.write_text("outside\n", encoding="utf-8")
        legacy_parent = root / ".codex/aidp"
        legacy_parent.mkdir(parents=True)
        (legacy_parent / "skills").symlink_to(external, target_is_directory=True)
        rc, _, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "codex")
        check("旧 Codex 命令根为 symlink → 不遍历、不删除外部内容",
              rc == 0 and (legacy_parent / "skills").is_symlink()
              and generated.is_dir() and _read(sentinel) == "outside\n")
    finally:
        _rm(root)
        shutil.rmtree(external, ignore_errors=True)

    # 旧根的祖先为 symlink 时，同样不得跟随到外部
    root = _mkrepo(markers=(".codex",))
    external = Path(tempfile.mkdtemp())
    try:
        generated = external / "skills/generated-command"
        generated.mkdir(parents=True)
        (generated / AS.GENERATED_FILE).write_text("native-command\n", encoding="utf-8")
        sentinel = external / "sentinel.txt"
        sentinel.write_text("outside ancestor\n", encoding="utf-8")
        (root / ".codex/aidp").symlink_to(external, target_is_directory=True)
        rc, _, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "codex")
        check("旧 Codex 根祖先为 symlink → 不跟随、不删除外部内容",
              rc == 0 and (root / ".codex/aidp").is_symlink()
              and generated.is_dir() and _read(sentinel) == "outside ancestor\n")
    finally:
        _rm(root)
        shutil.rmtree(external, ignore_errors=True)

    # 通用 _prune 对词法位于 root 外的路径拒绝操作
    root = _mkrepo(markers=(".codex",))
    external = Path(tempfile.mkdtemp())
    try:
        generated = external / "generated-command"
        generated.mkdir()
        (generated / AS.GENERATED_FILE).write_text("native-command\n", encoding="utf-8")
        plan = AS.Plan(root, True, "link")
        try:
            AS._prune(plan, external, set())
            no_error = True
        except ValueError:
            no_error = False
        check("_prune 词法越出 root → 外部目录保持且无写动作",
              no_error and generated.is_dir()
              and not any(action.get("op") not in (None, "normalized") for action in plan.actions))
    finally:
        _rm(root)
        shutil.rmtree(external, ignore_errors=True)

    # 新 Codex 命令 namespace 必须位于真实目录，symlink/文件均原子拒绝
    root = _mkrepo(markers=(".claude", ".codex"))
    external = Path(tempfile.mkdtemp())
    try:
        sentinel = external / "sentinel.txt"
        sentinel.write_text("outside\n", encoding="utf-8")
        namespace_parent = root / ".codex/skills"
        namespace_parent.mkdir(parents=True)
        (namespace_parent / "aidp").symlink_to(external, target_is_directory=True)
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude,codex")
        check("Codex 命令 namespace 为外部 symlink → exit2 且内外零副作用",
              rc == 2 and "真实目录" in out.get("error", "")
              and _read(sentinel) == "outside\n" and list(external.iterdir()) == [sentinel]
              and _read(root / "CLAUDE.md") == BODY and not (root / "AGENTS.md").exists()
              and not (root / ".codex/hooks.json").exists()
              and not (root / ".claude/commands").exists())
    finally:
        _rm(root)
        shutil.rmtree(external, ignore_errors=True)

    root = _mkrepo(markers=(".claude", ".codex"))
    try:
        namespace = root / ".codex/skills/aidp"
        namespace.parent.mkdir(parents=True)
        namespace.write_text("user file\n", encoding="utf-8")
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude,codex")
        check("Codex 命令 namespace 为普通文件 → exit2 且仓库零副作用",
              rc == 2 and "真实目录" in out.get("error", "")
              and _read(namespace) == "user file\n" and _read(root / "CLAUDE.md") == BODY
              and not (root / "AGENTS.md").exists() and not (root / ".codex/hooks.json").exists()
              and not (root / ".claude/commands").exists())
    finally:
        _rm(root)

    # 所有适配 namespace 的自身或祖先 symlink 均须在任何写入前 fail closed
    namespace_cases = (
        (".claude", "claude", False),
        (".claude/skills", "claude", False),
        (".claude/commands", "claude", False),
        (".claude/plugins", "claude", True),
        (".codex", "codex", False),
        (".codex/skills", "codex", False),
        (".dsh", "dsh", False),
        (".dsh/commands", "dsh", False),
        (".agents", "codex", False),
        (".agents/skills", "codex", False),
        (".agents/skills/chrome-devtools-mcp", "codex", True),
        (".agents/plugins", "codex", False),
    )
    for rel, agents_arg, needs_plugin in namespace_cases:
        root = _mkrepo()
        external = Path(tempfile.mkdtemp())
        try:
            if needs_plugin:
                _add_browser_plugin(root)
            sentinel = external / "sentinel.txt"
            sentinel.write_text(f"outside {rel}\n", encoding="utf-8")
            target = root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists() or target.is_symlink():
                if target.is_dir() and not target.is_symlink():
                    shutil.rmtree(target)
                else:
                    target.unlink()
            target.symlink_to(external, target_is_directory=True)
            external_before = sorted(path.name for path in external.iterdir())
            rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", agents_arg)
            check(f"适配 namespace symlink（{rel}）→ exit2 且内外零副作用",
                  rc == 2 and "真实目录" in out.get("error", "")
                  and target.is_symlink()
                  and sorted(path.name for path in external.iterdir()) == external_before
                  and _read(sentinel) == f"outside {rel}\n"
                  and _read(root / "CLAUDE.md") == BODY and not (root / "AGENTS.md").exists()
                  and not (root / ".gitignore").exists())
        finally:
            _rm(root)
            shutil.rmtree(external, ignore_errors=True)

    # 原生命令目标已有用户内容 → fail closed，不覆盖
    root = _mkrepo(markers=(".codex",))
    try:
        user_skill = root / ".codex/skills/aidp/sprint-dev/SKILL.md"
        user_skill.parent.mkdir(parents=True)
        user_skill.write_text("---\nname: user-sprint-dev\ndescription: keep\n---\n", encoding="utf-8")
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "codex")
        check("Codex 同名命令目标无生成标记 → fail closed 且用户内容保持",
              rc == 2 and "用户" in out.get("error", "")
              and "user-sprint-dev" in _read(user_skill))
    finally:
        _rm(root)

    root = _mkrepo(markers=(".dsh",))
    try:
        user_command = root / ".dsh/commands/sprint-dev.md"
        user_command.parent.mkdir(parents=True)
        user_command.write_text("# user command\n", encoding="utf-8")
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "dsh")
        check("DSH 同名命令目标无生成账本 → fail closed 且用户内容保持",
              rc == 2 and "用户" in out.get("error", "")
              and _read(user_command) == "# user command\n")
    finally:
        _rm(root)

    # 插件：Claude 项目插件 / Codex 项目级 skills + MCP / DSH 共享 skills + MCP
    root = _mkrepo(markers=(".claude", ".codex", ".dsh"))
    try:
        pl = _add_browser_plugin(root)
        (root / ".claude/settings.json").write_text(json.dumps({
            "extraKnownMarketplaces": {"user-market": {"source": {"source": "directory", "path": "./user"}}},
            "enabledPlugins": {"user-plugin@user-market": True},
        }), encoding="utf-8")
        (root / ".codex/config.toml").write_text(
            'model = "user-model"\n\n[mcp_servers.user-browser]\ncommand = "user-mcp"\n\n'
            '[plugins."user-plugin@local-repo"]\nenabled = true\n\n'
            '[plugins."chrome-devtools-mcp@local-repo"]\nenabled = true\n', encoding="utf-8")
        (root / ".dsh/mcp.json").write_text(json.dumps({
            "mcpServers": {"user-browser": {"command": "user-mcp", "args": ["--keep"]}}
        }), encoding="utf-8")

        # 旧版 Codex marketplace 包装：AIDP 生成项应清理，用户同目录内容必须保留
        legacy = root / ".agents/plugins/chrome-devtools-mcp"
        legacy.mkdir(parents=True)
        (legacy / AS.GENERATED_FILE).write_text("", encoding="utf-8")
        (legacy / "plugin.json").write_text('{"name":"chrome-devtools-mcp"}\n', encoding="utf-8")
        (root / ".agents/plugins/marketplace.json").write_text(
            '{"name":"local-repo","plugins":[]}\n', encoding="utf-8")
        (root / ".agents/plugins/.aidp-generated").write_text("marketplace\n", encoding="utf-8")
        user_plugin = root / ".agents/plugins/user-owned/note.txt"
        user_plugin.parent.mkdir(parents=True)
        user_plugin.write_text("keep me\n", encoding="utf-8")

        rc, out, _, _ = _run(SYNC_PY, "--root", str(root))
        st = json.loads(_read(root / ".claude/settings.json"))
        check("插件·Claude：完整项目级插件 + marketplace 启用",
              (root / ".claude/plugins/chrome-devtools-mcp/.claude-plugin/plugin.json").is_file()
              and st["enabledPlugins"].get("chrome-devtools-mcp@chrome-devtools-plugins") is True)
        shared_skill = root / ".agents/skills/chrome-devtools-mcp/skills/chrome-devtools"
        check("插件·Codex/DSH：从 .agents/skills 发现共享嵌套技能集合",
              (shared_skill / "SKILL.md").is_file()
              and not (root / ".codex/skills/chrome-devtools-mcp").exists())
        check("插件·Codex：不生成仓库 marketplace", not (root / ".agents/plugins/marketplace.json").exists())
        config = _read(root / ".codex/config.toml")
        check("插件·Codex：config.toml 注册 MCP server",
              "[mcp_servers.chrome-devtools]" in config
              and 'args = ["chrome-devtools-mcp@1.6.0"]' in config)
        check("插件·Codex：同步保留用户 config、MCP server 与 local-repo 插件项",
              'model = "user-model"' in config
              and "[mcp_servers.user-browser]" in config
              and 'command = "user-mcp"' in config
              and '[plugins."user-plugin@local-repo"]' in config
              and '[plugins."chrome-devtools-mcp@local-repo"]' not in config)
        check("插件·共享 SKILL 以 namespaced managed-copy 进入 .agents/skills",
              (shared_skill / "SKILL.md").is_file() and not shared_skill.is_symlink()
              and not (root / ".agents/skills/chrome-devtools").exists()
              and not (root / ".dsh/skills").exists())
        dsh_mcp = json.loads(_read(root / ".dsh/mcp.json"))
        check("插件·DSH：新增 chrome-devtools 且保留用户 server",
              "chrome-devtools" in dsh_mcp.get("mcpServers", {})
              and dsh_mcp.get("mcpServers", {}).get("user-browser", {}).get("command") == "user-mcp")
        check("插件·旧 Codex marketplace 包装完整清理、用户内容保留",
              not legacy.exists()
              and not (root / ".agents/plugins/marketplace.json").exists()
              and not (root / ".agents/plugins/.aidp-generated").exists()
              and user_plugin.is_file())
        source_skill = pl / "skills/chrome-devtools"
        check("插件·Codex+DSH：共享入口与 runtime plugin 同源且全实体",
              not shared_skill.is_symlink()
              and not (shared_skill / "SKILL.md").is_symlink()
              and not (shared_skill / "references/usage.md").is_symlink()
              and _read(shared_skill / "SKILL.md") == _read(source_skill / "SKILL.md")
              and _read(shared_skill / "references/usage.md") == _read(source_skill / "references/usage.md"))
        gi = _read(root / ".gitignore")
        check("插件生成物登记 .gitignore",
              "/.claude/plugins/chrome-devtools-mcp" in gi
              and "/.codex/skills/chrome-devtools-mcp" not in gi
              and "/.agents/skills/chrome-devtools-mcp" in gi)
        check("插件装配幂等", _run(SYNC_PY, "--root", str(root), "--check")[0] == 0)

        # 切换为 Codex-only：清理 DSH MCP，保留用户 server 与共享嵌套 SKILL
        _run(SYNC_PY, "--root", str(root), "--agents", "codex")
        dsh_after_switch = json.loads(_read(root / ".dsh/mcp.json"))
        claude_after_switch = json.loads(_read(root / ".claude/settings.json"))
        check("插件·切换 Codex-only：清理 Claude/DSH 配置并保留共享 SKILL",
              (shared_skill / "SKILL.md").is_file()
              and not (root / ".codex/skills/chrome-devtools-mcp").exists()
              and "chrome-devtools" not in dsh_after_switch.get("mcpServers", {})
              and dsh_after_switch.get("mcpServers", {}).get("user-browser", {}).get("command") == "user-mcp"
              and "chrome-devtools-plugins" not in claude_after_switch.get("extraKnownMarketplaces", {})
              and claude_after_switch.get("extraKnownMarketplaces", {}).get("user-market")
              and claude_after_switch.get("enabledPlugins", {}).get("user-plugin@user-market") is True
              and (shared_skill / "SKILL.md").is_file())

        # 用户自有命令不能因切换 Agent 被清理
        (root / ".dsh/commands").mkdir(parents=True, exist_ok=True)
        (root / ".dsh/commands/my-command.md").write_text("# user\n", encoding="utf-8")
        _run(SYNC_PY, "--root", str(root), "--agents", "codex")
        check("切换 Agent 不删除用户自有 DSH 命令", (root / ".dsh/commands/my-command.md").is_file())

        shutil.rmtree(pl)
        _run(SYNC_PY, "--root", str(root), "--agents", "claude,codex")
        config_after_delete = _read(root / ".codex/config.toml")
        dsh_after_delete = json.loads(_read(root / ".dsh/mcp.json"))
        claude_after_delete = json.loads(_read(root / ".claude/settings.json"))
        check("插件源删除 → 只清理 AIDP 入口/MCP/settings，用户配置与插件内容保留",
              not (root / ".claude/plugins/chrome-devtools-mcp").exists()
              and not (root / ".codex/skills/chrome-devtools-mcp").exists()
              and not shared_skill.exists()
              and "[mcp_servers.chrome-devtools]" not in config_after_delete
              and "[mcp_servers.user-browser]" in config_after_delete
              and '[plugins."user-plugin@local-repo"]' in config_after_delete
              and 'model = "user-model"' in config_after_delete
              and dsh_after_delete.get("mcpServers", {}).get("user-browser", {}).get("command") == "user-mcp"
              and "chrome-devtools" not in dsh_after_delete.get("mcpServers", {})
              and "chrome-devtools-plugins" not in claude_after_delete.get("extraKnownMarketplaces", {})
              and not any(key.startswith("chrome-devtools-mcp@")
                          for key in claude_after_delete.get("enabledPlugins", {}))
              and claude_after_delete.get("extraKnownMarketplaces", {}).get("user-market")
              and claude_after_delete.get("enabledPlugins", {}).get("user-plugin@user-market") is True
              and user_plugin.is_file())
    finally:
        _rm(root)

    # 未受管同名 MCP：配置一致则保留，不一致 fail closed
    root = _mkrepo(markers=(".codex",))
    try:
        _add_browser_plugin(root)
        config_path = root / ".codex/config.toml"
        unmanaged = ('model = "keep"\n\n[mcp_servers.chrome-devtools]\ncommand = "npx"\n'
                     'args = ["chrome-devtools-mcp@1.6.0"]\n')
        config_path.write_text(unmanaged, encoding="utf-8")
        rc, _, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "codex")
        config = _read(config_path)
        check("Codex 未受管同名 MCP 一致 → 原样保留且不接管",
              rc == 0 and config.count("[mcp_servers.chrome-devtools]") == 1
              and "AIDP-MCP chrome-devtools" not in config and 'model = "keep"' in config)
    finally:
        _rm(root)

    root = _mkrepo(markers=(".codex",))
    try:
        _add_browser_plugin(root)
        config_path = root / ".codex/config.toml"
        original = '[mcp_servers.chrome-devtools]\ncommand = "user-mcp"\n'
        config_path.write_text(original, encoding="utf-8")
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "codex")
        check("Codex 未受管同名 MCP 不一致 → fail closed 且原配置保持",
              rc == 2 and "冲突" in out.get("error", "") and _read(config_path) == original)
    finally:
        _rm(root)

    root = _mkrepo(markers=(".dsh",))
    try:
        _add_browser_plugin(root)
        mcp_path = root / ".dsh/mcp.json"
        unmanaged_data = {"mcpServers": {"chrome-devtools": {
            "command": "npx", "args": ["chrome-devtools-mcp@1.6.0"]}}}
        mcp_path.write_text(json.dumps(unmanaged_data), encoding="utf-8")
        rc, _, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "dsh")
        marker = root / AS.DSH_MCP_MANAGED
        _run(SYNC_PY, "--root", str(root), "--agents", "codex")
        after_switch = json.loads(_read(mcp_path) or "{}")
        check("DSH 未受管同名 MCP 一致 → 保留且切换 Agent 不删除",
              rc == 0 and "chrome-devtools" in after_switch.get("mcpServers", {})
              and "chrome-devtools" not in _read(marker))
    finally:
        _rm(root)

    root = _mkrepo(markers=(".dsh",))
    try:
        _add_browser_plugin(root)
        mcp_path = root / ".dsh/mcp.json"
        original_data = {"mcpServers": {"chrome-devtools": {"command": "user-mcp"}}}
        mcp_path.write_text(json.dumps(original_data), encoding="utf-8")
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "dsh")
        check("DSH 未受管同名 MCP 不一致 → fail closed 且用户 server 保持",
              rc == 2 and "冲突" in out.get("error", "")
              and json.loads(_read(mcp_path)) == original_data)
    finally:
        _rm(root)

    # 共享插件目标存在用户目录 → fail closed
    root = _mkrepo(markers=(".codex",))
    try:
        _add_browser_plugin(root)
        user_target = root / ".agents/skills/chrome-devtools-mcp/note.txt"
        user_target.parent.mkdir(parents=True)
        user_target.write_text("keep\n", encoding="utf-8")
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "codex")
        check("共享插件目标无生成标记 → fail closed 且用户目录保持",
              rc == 2 and "用户" in out.get("error", "") and _read(user_target) == "keep\n")
    finally:
        _rm(root)

    # Claude 插件目标存在用户目录 → preflight fail closed，无部分适配写入
    root = _mkrepo(markers=(".claude",))
    try:
        _add_browser_plugin(root)
        user_target = root / ".claude/plugins/chrome-devtools-mcp/note.txt"
        user_target.parent.mkdir(parents=True)
        user_target.write_text("keep claude plugin\n", encoding="utf-8")
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude")
        check("Claude 插件目标无生成证据 → fail closed、用户内容保持且无部分适配",
              rc == 2 and "用户" in out.get("error", "")
              and _read(user_target) == "keep claude plugin\n"
              and not (root / ".claude/commands/sprint-dev.md").exists()
              and not (root / ".claude/skills/demo-skill").exists()
              and not (root / ".claude/settings.json").exists())
    finally:
        _rm(root)

    # DSH 最后一个受管 server 删除时保留其他顶层配置
    root = _mkrepo(markers=(".dsh",))
    try:
        plugin = _add_browser_plugin(root)
        _run(SYNC_PY, "--root", str(root), "--agents", "dsh")
        mcp_path = root / ".dsh/mcp.json"
        data = json.loads(_read(mcp_path))
        data["transport"] = {"mode": "stdio", "timeout": 30}
        mcp_path.write_text(json.dumps(data), encoding="utf-8")
        shutil.rmtree(plugin)
        rc, _, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "dsh")
        after = json.loads(_read(mcp_path) or "{}")
        check("DSH 最后受管 server 移除 → 仅删空 mcpServers、保留顶层配置",
              rc == 0 and after == {"transport": {"mode": "stdio", "timeout": 30}})
    finally:
        _rm(root)

    # Claude 目标与配置错误必须在 memory/hooks/适配层写入前 fail closed
    root = _mkrepo(markers=(".claude", ".codex"))
    try:
        user_skill = root / ".claude/skills/demo-skill/SKILL.md"
        user_skill.parent.mkdir(parents=True)
        user_skill.write_text("# user skill\n", encoding="utf-8")
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude,codex")
        check("Claude SKILL 用户目标冲突 → 原子 fail closed",
              rc == 2 and "用户" in out.get("error", "") and _read(user_skill) == "# user skill\n"
              and _read(root / "CLAUDE.md") == BODY and not (root / "AGENTS.md").exists()
              and not (root / ".claude/commands").exists() and not (root / ".codex/hooks.json").exists())
    finally:
        _rm(root)

    root = _mkrepo(markers=(".claude", ".codex"))
    try:
        user_command = root / ".claude/commands/sprint-dev.md"
        user_command.parent.mkdir(parents=True)
        user_command.write_text("# user command\n", encoding="utf-8")
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude,codex")
        check("Claude command 用户目标冲突 → 原子 fail closed",
              rc == 2 and "用户" in out.get("error", "") and _read(user_command) == "# user command\n"
              and _read(root / "CLAUDE.md") == BODY and not (root / "AGENTS.md").exists()
              and not (root / ".claude/skills").exists() and not (root / ".codex/hooks.json").exists())
    finally:
        _rm(root)

    root = _mkrepo(markers=(".claude", ".codex"))
    try:
        _add_browser_plugin(root)
        settings = root / ".claude/settings.json"
        settings.write_text("{bad json", encoding="utf-8")
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude,codex")
        check("Claude settings 非法 → preflight 原子失败",
              rc == 2 and "JSON" in out.get("error", "") and _read(settings) == "{bad json"
              and _read(root / "CLAUDE.md") == BODY and not (root / "AGENTS.md").exists()
              and not (root / ".claude/plugins/chrome-devtools-mcp").exists()
              and not (root / ".codex/hooks.json").exists())
    finally:
        _rm(root)

    root = _mkrepo(markers=(".claude", ".codex"))
    try:
        _add_browser_plugin(root)
        settings = root / ".claude/settings.json"
        settings.write_text(json.dumps({"extraKnownMarketplaces": []}), encoding="utf-8")
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude,codex")
        check("Claude settings 字段类型错误 → preflight 原子失败",
              rc == 2 and "类型" in out.get("error", "") and not (root / "AGENTS.md").exists()
              and not (root / ".claude/plugins/chrome-devtools-mcp").exists())
    finally:
        _rm(root)

    root = _mkrepo(markers=(".claude", ".codex"))
    try:
        _add_browser_plugin(root)
        settings = root / ".claude/settings.json"
        settings.write_text(json.dumps({
            "extraKnownMarketplaces": {
                "chrome-devtools-plugins": {"source": {"source": "directory", "path": "./user"}}
            }
        }), encoding="utf-8")
        original = _read(settings)
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude,codex")
        check("Claude marketplace 用户配置冲突 → preflight 原子失败",
              rc == 2 and "冲突" in out.get("error", "") and _read(settings) == original
              and not (root / "AGENTS.md").exists()
              and not (root / ".claude/plugins/chrome-devtools-mcp").exists())
    finally:
        _rm(root)

    root = _mkrepo(markers=(".claude", ".codex"))
    try:
        hooks = root / ".codex/hooks.json"
        hooks.write_text("{bad hooks", encoding="utf-8")
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude,codex")
        check("Agent hook JSON 非法 → preflight 原子失败",
              rc == 2 and "hooks" in out.get("error", "") and _read(hooks) == "{bad hooks"
              and _read(root / "CLAUDE.md") == BODY and not (root / "AGENTS.md").exists()
              and not (root / ".claude/commands").exists())
    finally:
        _rm(root)

    malformed_hooks = [
        ("hooks 非对象", {"hooks": []}),
        ("Stop 非数组", {"hooks": {"Stop": {}}}),
        ("group 非对象", {"hooks": {"Stop": ["bad-group"]}}),
        ("group hooks 非数组", {"hooks": {"Stop": [{"hooks": {}}]}}),
        ("hook 非对象", {"hooks": {"Stop": [{"hooks": ["bad-hook"]}]}}),
    ]
    for label, payload in malformed_hooks:
        root = _mkrepo(markers=(".claude", ".codex"))
        try:
            hooks = root / ".codex/hooks.json"
            hooks.write_text(json.dumps(payload), encoding="utf-8")
            settings = root / ".claude/settings.json"
            settings.write_text(json.dumps({"permissions": {"allow": ["Bash(git status)"]}}), encoding="utf-8")
            original_settings = _read(settings)
            rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude,codex")
            check(f"Agent hook 结构错误（{label}）→ preflight 原子失败",
                  rc == 2 and "hooks" in out.get("error", "") and _read(hooks) == json.dumps(payload)
                  and _read(settings) == original_settings and _read(root / "CLAUDE.md") == BODY
                  and not (root / "AGENTS.md").exists() and not (root / ".claude/commands").exists())
        finally:
            _rm(root)

    # Codex features：false 精确替换，重复键/section 原子拒绝
    root = _mkrepo(markers=(".codex",))
    try:
        config = root / ".codex/config.toml"
        config.write_text('[features]\nother = true\ncodex_hooks = false # keep this comment\n', encoding="utf-8")
        rc, _, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "codex")
        text = _read(config)
        check("Codex codex_hooks=false 带注释 → 原位替换为单个 true 并保留注释",
              rc == 0 and text.count("codex_hooks") == 1
              and "codex_hooks = true # keep this comment" in text
              and "codex_hooks = false" not in text and text.count("[features]") == 1
              and "other = true" in text)
    finally:
        _rm(root)

    for label, config_text in (
        ("重复 codex_hooks", '[features]\ncodex_hooks = false\ncodex_hooks = true\n'),
        ("重复 features section", '[features]\nother = true\n\n[features]\ncodex_hooks = false\n'),
    ):
        root = _mkrepo(markers=(".claude", ".codex"))
        try:
            config = root / ".codex/config.toml"
            config.write_text(config_text, encoding="utf-8")
            rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude,codex")
            check(f"Codex features 异常（{label}）→ preflight 原子失败",
                  rc == 2 and "features" in out.get("error", "").lower()
                  and _read(config) == config_text and _read(root / "CLAUDE.md") == BODY
                  and not (root / "AGENTS.md").exists() and not (root / ".codex/hooks.json").exists()
                  and not (root / ".claude/commands").exists())
        finally:
            _rm(root)

    root = _mkrepo(markers=(".claude", ".codex"))
    try:
        _add_browser_plugin(root)
        marker = root / AS.CLAUDE_PLUGIN_MANAGED
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("[]", encoding="utf-8")
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude,codex")
        check("Claude managed marker 类型错误 → preflight 原子失败",
              rc == 2 and "marker" in out.get("error", "").lower()
              and _read(marker) == "[]" and not (root / "AGENTS.md").exists()
              and not (root / ".claude/plugins/chrome-devtools-mcp").exists())
    finally:
        _rm(root)

    root = _mkrepo(markers=(".claude", ".codex"))
    try:
        plugin = _add_browser_plugin(root)
        marketplace = plugin / ".claude-plugin/marketplace.json"
        marketplace.write_text("{bad json", encoding="utf-8")
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude,codex")
        check("Claude marketplace 非法 → preflight 原子失败",
              rc == 2 and "marketplace" in out.get("error", "").lower()
              and not (root / "AGENTS.md").exists()
              and not (root / ".claude/plugins/chrome-devtools-mcp").exists()
              and not (root / ".codex/hooks.json").exists())
    finally:
        _rm(root)

    root = _mkrepo(markers=(".claude", ".codex"))
    try:
        plugin = _add_browser_plugin(root)
        marketplace = plugin / ".claude-plugin/marketplace.json"
        marketplace.write_text(json.dumps({"name": "chrome-devtools-plugins", "plugins": {}}),
                               encoding="utf-8")
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude,codex")
        check("Claude marketplace 字段类型错误 → preflight 原子失败",
              rc == 2 and "类型" in out.get("error", "") and not (root / "AGENTS.md").exists()
              and not (root / ".claude/plugins/chrome-devtools-mcp").exists())
    finally:
        _rm(root)

    # Codex MCP 声明含未支持字段 → 写入前 fail closed，错误列出 server/字段
    root = _mkrepo(markers=(".claude", ".codex"))
    try:
        plugin = _add_browser_plugin(root)
        manifest_path = plugin / ".claude-plugin/plugin.json"
        manifest = json.loads(_read(manifest_path))
        manifest["mcpServers"]["chrome-devtools"].update({
            "env": {"TOKEN": "x"}, "cwd": "/tmp", "headers": {"X-Test": "1"},
        })
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude,codex")
        error = out.get("error", "")
        check("Codex MCP 未支持字段 → preflight 原子 fail closed",
              rc == 2 and "chrome-devtools" in error and all(key in error for key in ("env", "cwd", "headers"))
              and _read(root / "CLAUDE.md") == BODY and not (root / "AGENTS.md").exists()
              and not (root / ".claude/plugins/chrome-devtools-mcp").exists()
              and not (root / ".codex/config.toml").exists()
              and not (root / ".codex/hooks.json").exists())
    finally:
        _rm(root)

    # 插件 copy 模式：三端均为内容完整的真实副本
    root = _mkrepo(markers=(".claude", ".codex", ".dsh"))
    try:
        pl = _add_browser_plugin(root)
        rc, _, _, _ = _run(SYNC_PY, "--root", str(root), "--mode", "copy")
        claude_plugin = root / ".claude/plugins/chrome-devtools-mcp"
        shared_plugin_skill = root / ".agents/skills/chrome-devtools-mcp/skills/chrome-devtools"
        source_skill = pl / "skills/chrome-devtools"
        check("插件 copy·Claude：完整项目插件为真实副本",
              rc == 0 and claude_plugin.is_dir() and not claude_plugin.is_symlink()
              and not (claude_plugin / ".claude-plugin/plugin.json").is_symlink()
              and _read(claude_plugin / ".claude-plugin/plugin.json")
              == _read(pl / ".claude-plugin/plugin.json"))
        check("插件 copy·Codex/DSH：共享嵌套 skills 为内容完整的真实副本",
              shared_plugin_skill.is_dir() and not shared_plugin_skill.is_symlink()
              and not (shared_plugin_skill / "SKILL.md").is_symlink()
              and not (shared_plugin_skill / "references/usage.md").is_symlink()
              and _read(shared_plugin_skill / "SKILL.md") == _read(source_skill / "SKILL.md")
              and _read(shared_plugin_skill / "references/usage.md")
              == _read(source_skill / "references/usage.md")
              and not (root / ".codex/skills/chrome-devtools-mcp").exists()
              and not (root / ".agents/skills/chrome-devtools").exists())
    finally:
        _rm(root)

    # 旧 Codex 专属插件入口即使是悬空 symlink 也必须被识别并清理
    root = _mkrepo(markers=(".codex",))
    try:
        _add_browser_plugin(root)
        legacy = root / ".codex/skills/chrome-devtools-mcp"
        legacy.parent.mkdir(parents=True, exist_ok=True)
        legacy.symlink_to(root / ".aidp/plugins/chrome-devtools-mcp/skills/missing-old-plugin",
                          target_is_directory=True)
        rc, _, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "codex")
        shared = root / ".agents/skills/chrome-devtools-mcp/skills/chrome-devtools/SKILL.md"
        check("悬空旧 Codex 插件 symlink → 清理且改用共享嵌套 SKILL",
              rc == 0 and not os.path.lexists(legacy) and shared.is_file())
    finally:
        _rm(root)

    # 插件 SKILL 与公共 SKILL 同名 → fail closed
    root = _mkrepo(markers=(".dsh",))
    try:
        pl = root / ".aidp/plugins/demo-plugin"
        (pl / ".claude-plugin").mkdir(parents=True)
        (pl / ".claude-plugin/plugin.json").write_text('{"name":"demo-plugin"}\n', encoding="utf-8")
        (pl / "skills/demo-skill").mkdir(parents=True)
        (pl / "skills/demo-skill/SKILL.md").write_text("---\nname: demo-skill\n---\n", encoding="utf-8")
        rc, out, stdout, stderr = _run(SYNC_PY, "--root", str(root))
        check("插件 SKILL 与公共 SKILL 重名 → 非零退出并提示冲突",
              rc != 0 and "冲突" in (out.get("error", "") + stdout + stderr))
    finally:
        _rm(root)

    root = _mkrepo(markers=(".codex",))
    try:
        pl = root / ".aidp/plugins/demo-plugin"
        (pl / ".claude-plugin").mkdir(parents=True)
        (pl / ".claude-plugin/plugin.json").write_text('{"name":"demo-plugin"}\n', encoding="utf-8")
        (pl / "skills/demo-skill").mkdir(parents=True)
        (pl / "skills/demo-skill/SKILL.md").write_text("---\nname: demo-skill\n---\n", encoding="utf-8")
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "codex")
        check("Codex-only 也检查插件 SKILL 与公共 SKILL 重名",
              rc == 2 and "冲突" in out.get("error", ""))
    finally:
        _rm(root)

    root = _mkrepo(markers=(".codex",))
    try:
        pl = root / ".aidp/plugins/demo-plugin"
        (pl / ".claude-plugin").mkdir(parents=True)
        (pl / ".claude-plugin/plugin.json").write_text('{"name":"demo-plugin"}\n', encoding="utf-8")
        (pl / "skills/sprint-dev").mkdir(parents=True)
        (pl / "skills/sprint-dev/SKILL.md").write_text("---\nname: sprint-dev\n---\n", encoding="utf-8")
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "codex")
        check("插件 SKILL 与命令重名 → Codex-only fail closed",
              rc == 2 and "冲突" in out.get("error", ""))
    finally:
        _rm(root)

    root = _mkrepo(markers=(".codex",))
    try:
        for plugin_name in ("plugin-a", "plugin-b"):
            pl = root / ".aidp/plugins" / plugin_name
            (pl / ".claude-plugin").mkdir(parents=True)
            (pl / ".claude-plugin/plugin.json").write_text(
                json.dumps({"name": plugin_name}), encoding="utf-8")
            (pl / "skills/shared-name").mkdir(parents=True)
            (pl / "skills/shared-name/SKILL.md").write_text(
                "---\nname: shared-name\n---\n", encoding="utf-8")
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "codex")
        check("插件之间 SKILL 重名 → Codex-only fail closed",
              rc == 2 and "冲突" in out.get("error", ""))
    finally:
        _rm(root)

    rc, out, _, _ = _run(SYNC_PY, "--self-check")
    check("agent_sync --self-check 通过", rc == 0 and out.get("self_check") == "pass")


def test_user_stop_hook_with_same_basename_is_preserved():
    print("【Stop hook：用户同名脚本不可覆盖】")
    root = _mkrepo(markers=(".claude",))
    try:
        custom = {"type": "command", "command": "python3 tools/autopilot-stop-guard.py", "timeout": 15}
        external = {"type": "command", "command": "python3 /opt/user-tools/.aidp/hooks/autopilot-stop-guard.py"}
        other = {"type": "command", "command": "python3 tools/notify.py"}
        settings = {
            "permissions": {"allow": ["Bash(git status)"]},
            "hooks": {"Stop": [{"matcher": "", "hooks": [custom, external, other]}],
                      "PreToolUse": [{"hooks": [other]}]},
        }
        path = root / ".claude/settings.json"
        path.write_text(json.dumps(settings), encoding="utf-8")
        rc, _, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude")
        merged = json.loads(_read(path))
        stop = merged["hooks"]["Stop"]
        check("用户同名 Stop hook 及其他配置保持不变，AIDP hook 独立存在",
              rc == 0 and merged["permissions"] == settings["permissions"]
              and merged["hooks"]["PreToolUse"] == settings["hooks"]["PreToolUse"]
              and stop[0] == settings["hooks"]["Stop"][0]
              and len(stop) == 2
              and stop[1]["hooks"] == [{"type": "command", "command": AS._hook_cmd("claude")}])
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude", "--check")
        check("用户同名 Stop hook 与 AIDP hook 二次同步幂等",
              rc == 0 and out.get("actions") == [])
    finally:
        _rm(root)


def test_memory_shell_comments_do_not_hide_rules():
    check("合法多行 HTML 注释加导入仍是薄壳",
          AS._is_shell("<!--\n generated import\n-->\n@AGENTS.md\n"))
    check("注释同一行的独有规则不能被当成薄壳",
          not AS._is_shell("<!-- note --> 独有规则\n@AGENTS.md\n"))
    check("未闭合注释不能被当成薄壳",
          not AS._is_shell("<!-- 独有规则\n@AGENTS.md\n"))


def _backups(root):
    return sorted(root.glob(".aidp-backup-*"))


QUEUE_HEADER_LINES = "# AIDP 语义改写待办清单（测试夹具）\n\n"


def test_memory_migration_backs_up_and_keeps_queue_consistent():
    print("【agent_sync 单独迁移旧记忆形态：先备份、改写队列同步、三种旧形态幂等】")
    # ① 只有 CLAUDE.md 正文：备份原文 → 搬入 AGENTS.md → CLAUDE.md 成薄壳；幂等
    root = _mkrepo(markers=(".claude",))
    try:
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude")
        saved = _backups(root)
        check("① 只有 CLAUDE.md 正文：迁移前备份原文到 .aidp-backup-<时间戳>/CLAUDE.md",
              rc == 0 and len(saved) == 1 and _read(saved[0] / "CLAUDE.md") == BODY)
        check("① 正文已搬进 AGENTS.md、CLAUDE.md 成薄壳",
              _read(root / "AGENTS.md") == BODY and _read(root / "CLAUDE.md") == AS.SHELL_BODY)
        check("① 备份动作写进输出", any(a.get("op") == "backup" and "CLAUDE.md" in a.get("path", "")
                                   for a in out.get("actions", [])))
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude")
        check("① 二次运行幂等：无新备份、无记忆文件动作",
              rc == 0 and len(_backups(root)) == 1
              and not [a for a in out.get("actions", []) if a.get("path") in ("CLAUDE.md", "AGENTS.md")])
    finally:
        _rm(root)

    # ② 只有 AGENTS.md 正文：不改正文、不备份（只补薄壳）
    root = _mkrepo(markers=(".claude",), claude_md=None, agents_md=BODY)
    try:
        rc, _, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude")
        check("② 只有 AGENTS.md 正文：正文不变、补薄壳、无需备份",
              rc == 0 and _read(root / "AGENTS.md") == BODY and _read(root / "CLAUDE.md") == AS.SHELL_BODY
              and not _backups(root))
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude", "--check")
        check("② 幂等", rc == 0 and out.get("actions") == [])
    finally:
        _rm(root)

    # ③ 两份并存且不同：拒绝，两份原文与备份目录均不出现
    root = _mkrepo(markers=(".claude",), agents_md=BODY + "\n团队补充。\n")
    try:
        before = (_read(root / "AGENTS.md"), _read(root / "CLAUDE.md"))
        for _ in range(2):
            rc, out, _, err = _run(SYNC_PY, "--root", str(root), "--agents", "claude")
            check("③ 两份并存且不同：拒绝（exit 2）、两份原文不变、不产生备份",
                  rc == 2 and (_read(root / "AGENTS.md"), _read(root / "CLAUDE.md")) == before
                  and not _backups(root))
    finally:
        _rm(root)

    # ④ 并存且相同：CLAUDE.md 归一为薄壳，原文先备份；幂等
    root = _mkrepo(markers=(".claude",), agents_md=BODY)
    try:
        rc, _, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude")
        saved = _backups(root)
        check("④ 两份相同：CLAUDE.md 先备份再归一为薄壳，AGENTS.md 不动",
              rc == 0 and len(saved) == 1 and _read(saved[0] / "CLAUDE.md") == BODY
              and not (saved[0] / "AGENTS.md").exists()
              and _read(root / "AGENTS.md") == BODY and _read(root / "CLAUDE.md") == AS.SHELL_BODY)
        _run(SYNC_PY, "--root", str(root), "--agents", "claude")
        check("④ 幂等：无新备份", len(_backups(root)) == 1)
    finally:
        _rm(root)

    # ⑤ --check 不落盘（不建备份、不改文件）
    root = _mkrepo(markers=(".claude",))
    try:
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude", "--check")
        check("⑤ --check：报告漂移但不备份、不改写",
              rc == 1 and not _backups(root) and _read(root / "CLAUDE.md") == BODY
              and not (root / "AGENTS.md").exists())
    finally:
        _rm(root)

    # ⑥ 队列里指向 CLAUDE.md 的待办随迁移改指 AGENTS.md；指纹列不变；其余行与表头原样
    root = _mkrepo(markers=(".claude",))
    try:
        sha = hashlib_sha256(BODY)
        queue = (QUEUE_HEADER_LINES + f"CLAUDE.md\t.claude/skills/x/assets/AGENTS.md.tpl\t{sha}\t[]\n"
                 + "docs/README.md\t.claude/skills/x/assets/docs/README.md\tabc\n")
        (root / ".aidp-rewrite-queue.txt").write_text(queue, encoding="utf-8")
        rc, _, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude")
        expect = queue.replace("CLAUDE.md\t", "AGENTS.md\t", 1)
        check("⑥ 队列目标 CLAUDE.md → AGENTS.md，其余内容原样",
              rc == 0 and _read(root / ".aidp-rewrite-queue.txt") == expect)
        check("⑥ 队列里的指纹仍等于目标文件当前 sha256（未被误判为已改写）",
              hashlib_sha256(_read(root / "AGENTS.md")) == sha)
        _run(SYNC_PY, "--root", str(root), "--agents", "claude")
        check("⑥ 幂等", _read(root / ".aidp-rewrite-queue.txt") == expect)
    finally:
        _rm(root)

    # ⑦ 队列已有 AGENTS.md 待办：不重复入队
    root = _mkrepo(markers=(".claude",))
    try:
        queue = (QUEUE_HEADER_LINES + "AGENTS.md\tt\tx\n" + "CLAUDE.md\tt\tx\n")
        (root / ".aidp-rewrite-queue.txt").write_text(queue, encoding="utf-8")
        _run(SYNC_PY, "--root", str(root), "--agents", "claude")
        text = _read(root / ".aidp-rewrite-queue.txt")
        check("⑦ 已有 AGENTS.md 待办时丢弃 CLAUDE.md 重复项", text.count("AGENTS.md\t") == 1 and "CLAUDE.md\t" not in text)
    finally:
        _rm(root)

    # ⑧ 队列不可读：拒绝迁移并指向 upgrade，文件不动
    root = _mkrepo(markers=(".claude",))
    try:
        (root / ".aidp-rewrite-queue.txt").write_bytes(b"\xff\xfe\x00bad")
        rc, out, _, err = _run(SYNC_PY, "--root", str(root), "--agents", "claude")
        check("⑧ 队列不可读 → 拒绝（exit 2）并指向 upgrade，CLAUDE.md 不动、无 AGENTS.md",
              rc == 2 and "upgrade" in (out.get("error", "") + err)
              and _read(root / "CLAUDE.md") == BODY and not (root / "AGENTS.md").exists() and not _backups(root))
    finally:
        _rm(root)


def hashlib_sha256(text):
    import hashlib
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_different_memory_bodies_fail_closed():
    for agents in ("claude,codex", "claude,dsh", "claude", "codex"):
        for extra in ((), ("--check",)):
            root = _mkrepo(markers=(".claude", ".codex"), agents_md=BODY,
                           claude_md="@AGENTS.md\n\n独有规则：禁止删除项目数据。\n")
            try:
                before = {p.relative_to(root): p.read_bytes() for p in root.rglob("*")
                          if p.is_file() and ".git" not in p.relative_to(root).parts}
                rc, out, _, err = _run(SYNC_PY, "--root", str(root), "--agents", agents, *extra)
                after = {p.relative_to(root): p.read_bytes() for p in root.rglob("*")
                         if p.is_file() and ".git" not in p.relative_to(root).parts}
                message = out.get("error", "") + err
                check(f"{agents} {extra} 双正文冲突拒绝执行且所有文件不变",
                      rc == 2 and "AGENTS.md" in message and "CLAUDE.md" in message
                      and "冲突" in message and before == after)
            finally:
                _rm(root)


PRETOOL_CLAUDE = PY_LAUNCHER + ' "$CLAUDE_PROJECT_DIR/.claude/hooks/pretool-guard.py"'
PRETOOL_CODEX = PY_LAUNCHER + ' "${PWD}/.agents/hooks/pretool-guard.py" --agent codex'


def _pretool_groups(path):
    return json.loads(_read(path)).get("hooks", {}).get("PreToolUse", [])


def test_pretool_hook_wiring_per_agent():
    print("【PreToolUse hook：三端装配（Claude / Codex 写入，DSH 未证实不写）】")
    root = _mkrepo(markers=(".claude", ".codex", ".dsh"), pretool=True)
    try:
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude,codex,dsh")
        claude = _pretool_groups(root / ".claude/settings.json")
        codex = _pretool_groups(root / ".codex/hooks.json")
        check("Claude：PreToolUse 单一托管组，matcher 覆盖 Bash 与编辑类工具",
              rc == 0 and claude == [{"matcher": AS.PRETOOL_MATCHER["claude"],
                                      "hooks": [{"type": "command", "command": PRETOOL_CLAUDE}]}]
              and all(t in AS.PRETOOL_MATCHER["claude"].split("|")
                      for t in ("Bash", "Edit", "Write", "MultiEdit")))
        check("Codex：PreToolUse 匹配 Bash 与 apply_patch，命令带 --agent codex",
              codex == [{"matcher": "Bash|shell|shell_command|exec_command|local_shell|apply_patch|Edit|Write",
                         "hooks": [{"type": "command", "command": PRETOOL_CODEX}]}])
        dsh = json.loads(_read(root / ".dsh/hooks.json"))
        check("DSH：未证实 → 不写 PreToolUse，Stop hook 照常", "PreToolUse" not in dsh["hooks"]
              and "Stop" in dsh["hooks"])
        check("DSH：输出 notes 说明未装配原因", any("DeepSeek Harness" in n for n in out.get("notes", [])))
        check("Stop hook 不受影响", json.loads(_read(root / ".claude/settings.json"))["hooks"]["Stop"][0]["hooks"][0][
            "command"] == AS._hook_cmd("claude"))
        before = {p: _read(root / p) for p in (".claude/settings.json", ".codex/hooks.json", ".dsh/hooks.json")}
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude,codex,dsh")
        check("重复运行幂等（零写入、字节不变）", rc == 0 and not out["drift"]
              and before == {p: _read(root / p) for p in before})
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude,codex,dsh", "--check")
        check("--check 无漂移", rc == 0 and out["drift"] is False)
        for mode in ("link", "copy"):
            rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude,codex", "--mode", mode)
            check(f"--mode {mode} 同样幂等（PreToolUse 不重复追加）", rc == 0
                  and len(_pretool_groups(root / ".claude/settings.json")) == 1
                  and len(_pretool_groups(root / ".codex/hooks.json")) == 1)
    finally:
        _rm(root)


def test_pretool_hook_without_source_is_not_written():
    print("【PreToolUse hook：无脚本不写】")
    root = _mkrepo(markers=(".claude",))
    try:
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude")
        check("运行包无 pretool-guard.py → 不写 PreToolUse", rc == 0
              and "PreToolUse" not in json.loads(_read(root / ".claude/settings.json"))["hooks"])
    finally:
        _rm(root)


def test_user_pretool_hooks_are_preserved():
    print("【PreToolUse hook：用户已有配置不被动，只替换自己托管的命令】")
    root = _mkrepo(markers=(".claude", ".codex"), pretool=True)
    try:
        user_bash = {"matcher": "Bash", "hooks": [{"type": "command", "command": "python3 tools/audit.py",
                                                   "timeout": 5}]}
        same_name = {"matcher": "Edit", "hooks": [{"type": "command",
                                                   "command": "python3 /opt/user-tools/.aidp/hooks/pretool-guard.py"}]}
        legacy_mixed = {"matcher": "Bash|Write", "hooks": [
            {"type": "command", "command": "python3 tools/keep.py"},
            {"type": "command", "command": f"python3 {AS.STOP_GUARD_REL.replace('autopilot-stop-guard', 'pretool-guard')}"}]}
        settings = {"permissions": {"allow": ["Bash(git status)"]},
                    "hooks": {"PreToolUse": [user_bash, same_name, legacy_mixed],
                              "PostToolUse": [{"hooks": [{"type": "command", "command": "python3 tools/post.py"}]}]}}
        path = root / ".claude/settings.json"
        path.write_text(json.dumps(settings), encoding="utf-8")
        rc, _, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude")
        merged = json.loads(_read(path))
        groups = merged["hooks"]["PreToolUse"]
        check("用户 Bash/同名脚本 PreToolUse 组原样保留", rc == 0 and groups[0] == user_bash and groups[1] == same_name)
        check("混合组里只摘出托管命令，用户命令留在原组",
              groups[2] == {"matcher": "Bash|Write", "hooks": [{"type": "command", "command": "python3 tools/keep.py"}]})
        check("托管命令独占新组且只出现一次",
              groups[3] == {"matcher": AS.PRETOOL_MATCHER["claude"],
                            "hooks": [{"type": "command", "command": PRETOOL_CLAUDE}]} and len(groups) == 4)
        check("其他事件与权限配置不变", merged["permissions"] == settings["permissions"]
              and merged["hooks"]["PostToolUse"] == settings["hooks"]["PostToolUse"])
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude", "--check")
        check("二次同步幂等", rc == 0 and out.get("actions") == [])
        # 旧路径纯托管组 → 原位升级 matcher 与命令，位置不变
        settings["hooks"]["PreToolUse"] = [
            user_bash, {"matcher": "Bash", "hooks": [
                {"type": "command", "command": f"python3 {AS.STOP_GUARD_REL.replace('autopilot-stop-guard', 'pretool-guard')}"}]},
            same_name]
        path.write_text(json.dumps(settings), encoding="utf-8")
        _run(SYNC_PY, "--root", str(root), "--agents", "claude")
        groups = json.loads(_read(path))["hooks"]["PreToolUse"]
        check("旧托管组原位升级 matcher/命令，不改变用户组顺序",
              groups[0] == user_bash and groups[2] == same_name and len(groups) == 3
              and groups[1] == {"matcher": AS.PRETOOL_MATCHER["claude"],
                                "hooks": [{"type": "command", "command": PRETOOL_CLAUDE}]})
        # Codex 同理
        codex_user = {"matcher": "Bash", "hooks": [{"type": "command", "command": "python3 tools/c.py"}]}
        (root / ".codex/hooks.json").write_text(json.dumps({"hooks": {"PreToolUse": [codex_user]}}), encoding="utf-8")
        _run(SYNC_PY, "--root", str(root), "--agents", "codex")
        groups = _pretool_groups(root / ".codex/hooks.json")
        check("Codex：用户 PreToolUse 保留并追加托管组", groups[0] == codex_user and len(groups) == 2
              and groups[1]["hooks"][0]["command"] == PRETOOL_CODEX)
    finally:
        _rm(root)


def test_pretool_merge_unit_and_structure_errors():
    print("【PreToolUse hook：合并单元 / 结构错误 fail closed】")
    cmd, matcher = PRETOOL_CLAUDE, AS.PRETOOL_MATCHER["claude"]
    dup = {"hooks": {"PreToolUse": [
        {"matcher": "Bash", "hooks": [{"type": "command", "command": cmd}]},
        {"matcher": "Edit", "hooks": [{"type": "command", "command": cmd}]}]}}
    groups = AS._merge_pretool_hook(dup, cmd, matcher)["hooks"]["PreToolUse"]
    check("重复托管组并成一个", groups == [{"matcher": matcher, "hooks": [{"type": "command", "command": cmd}]}])
    check("空配置 → 新增一个托管组", AS._merge_pretool_hook({}, cmd, matcher)["hooks"]["PreToolUse"][0]["matcher"] == matcher)
    check("托管识别：只认本项目路径，不认外部同名脚本",
          AS._is_managed_pretool_hook(PRETOOL_CLAUDE) and AS._is_managed_pretool_hook(PRETOOL_CODEX)
          and not AS._is_managed_pretool_hook("python3 /opt/x/.claude/hooks/pretool-guard.py")
          and not AS._is_managed_pretool_hook("python3 tools/pretool-guard.py"))
    bad_cases = [("PreToolUse 非数组", {"hooks": {"PreToolUse": {}}}),
                 ("group 非对象", {"hooks": {"PreToolUse": ["x"]}}),
                 ("matcher 非字符串", {"hooks": {"PreToolUse": [{"matcher": 3, "hooks": []}]}})]
    for label, payload in bad_cases:
        root = _mkrepo(markers=(".codex",), pretool=True)
        try:
            path = root / ".codex/hooks.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "codex")
            check(f"结构错误（{label}）→ 原子失败且不改文件",
                  rc == 2 and "hooks" in out.get("error", "") and _read(path) == json.dumps(payload)
                  and not (root / ".codex/config.toml").exists())
        finally:
            _rm(root)


def test_pretool_hook_from_native_runtime():
    print("【PreToolUse hook：运行根降层同址（identity）】")
    for agents, runtime_rel, marker, target, want in (
            ("claude", ".claude", ".claude", ".claude/settings.json", PRETOOL_CLAUDE),
            ("codex", ".agents", ".codex", ".codex/hooks.json", PRETOOL_CODEX)):
        root = _mkrepo(markers=(marker,), pretool=True)
        try:
            _move_source_into_runtime(root, runtime_rel)
            script = root / runtime_rel / "scripts/agent_sync.py"
            rc, out, _, _ = _run(str(script), "--root", str(root), "--agents", agents)
            groups = _pretool_groups(root / target)
            check(f"{agents}：原生运行根下装配 PreToolUse 且脚本路径指向运行根",
                  rc == 0 and len(groups) == 1 and groups[0]["hooks"][0]["command"] == want
                  and (root / runtime_rel / "hooks/pretool-guard.py").is_file())
            rc, checked, _, _ = _run(str(script), "--root", str(root), "--agents", agents, "--check")
            check(f"{agents}：原生运行根 --check 无漂移", rc == 0 and checked.get("drift") is False)
        finally:
            _rm(root)


def test_managed_stop_hook_path_boundaries():
    print("【Stop hook：只识别项目内托管路径】")
    root = Path(tempfile.mkdtemp()) / "demo-app"
    root.mkdir()
    try:
        legacy = AS.STOP_GUARD_REL
        claude = AS._hook_rel("claude")
        shared = AS._hook_rel("codex")
        managed = (
            f"python3 {legacy}",
            f'python3 "$CLAUDE_PROJECT_DIR/{legacy}"',
            AS._hook_cmd("claude"),
            AS._hook_cmd("codex"),
            AS._hook_cmd("dsh"),
            f"python3 {root / legacy}",
            f'python3 "{root / claude}"',
            f"python3 {root / shared} --agent codex",
        )
        for command in managed:
            check(f"识别项目内托管 hook：{command}", AS._is_managed_stop_hook(command, root))

        external = (
            f"python3 /opt/user-tools/{legacy}",
            f"python3 /opt/user-tools/{claude}",
            f"python3 /opt/user-tools/{shared} --agent codex",
            f"python3 {root.parent / (root.name + '-other') / legacy}",
            f"python3 {root}/../outside/{legacy}",
            f"python3 old/{legacy}",
            f'python3 "$CLAUDE_PROJECT_DIR/../outside/{claude}"',
            f'python3 "${{PWD}}/../outside/{shared}" --agent codex',
            f'python3 "{root / legacy}',
        )
        for command in external:
            check(f"拒绝非托管 hook：{command}", not AS._is_managed_stop_hook(command, root))
        check("没有项目根时拒绝绝对路径", not AS._is_managed_stop_hook(f"python3 {root / legacy}"))
    finally:
        _rm(root)


def test_sync_executes_from_native_runtime_without_root_aidp():
    print("【agent_sync：从 Agent 原生 runtime 执行，无根 .aidp】")
    cases = (
        ("claude", ".claude", ".claude/scripts/agent_sync.py",
         ".claude/commands/sprint-dev.md", ".claude/skills/demo-skill/SKILL.md"),
        ("codex,dsh", ".agents", ".agents/scripts/agent_sync.py",
         ".dsh/commands/sprint-dev.md", ".agents/skills/demo-skill/SKILL.md"),
    )
    for agents, runtime_rel, script_rel, command_rel, skill_rel in cases:
        root = _mkrepo(markers=tuple(f".{name}" for name in agents.split(",")))
        try:
            _add_browser_plugin(root)
            _move_source_into_runtime(root, runtime_rel)
            script = root / script_rel
            rc, out, _, _ = _run(str(script), "--root", str(root), "--agents", agents)
            check(f"{agents}：无根 .aidp 仍可装配",
                  rc == 0 and not (root / ".aidp").exists()
                  and (root / command_rel).is_file()
                  and (root / skill_rel).is_file())
            check(f"{agents}：原生 runtime 装配结果为 managed-copy",
                  not (root / command_rel).is_symlink()
                  and not (root / skill_rel).parent.is_symlink())
            rc, checked, _, _ = _run(
                str(script), "--root", str(root), "--agents", agents, "--check",
            )
            check(f"{agents}：无根 .aidp 的 --check 一致",
                  rc == 0 and checked.get("drift") is False)
        finally:
            _rm(root)


def test_native_runtime_managed_copy_contract():
    print("【Agent 原生运行包：managed-copy + DSH 嵌套 SKILL 契约】")
    root = _mkrepo(markers=(".claude", ".codex", ".dsh"))
    try:
        _add_browser_plugin(root)
        rc, out, _, _ = _run(
            SYNC_PY, "--root", str(root), "--agents", "claude,codex,dsh",
            "--mode", "link",
        )
        generated = (
            root / ".claude/skills/demo-skill",
            root / ".claude/commands/sprint-dev.md",
            root / ".agents/skills/demo-skill",
            root / ".codex/skills/aidp/sprint-dev",
            root / ".dsh/commands/sprint-dev.md",
        )
        check("新布局统一使用 managed-copy，不生成 symlink",
              rc == 0 and all(path.exists() and not path.is_symlink() for path in generated))
        nested = root / ".agents/skills/chrome-devtools-mcp/skills/chrome-devtools/SKILL.md"
        check("DSH/Codex 插件 SKILL 使用 namespaced 嵌套布局",
              nested.is_file() and not (root / ".agents/skills/chrome-devtools").exists())
        check("旧 link 参数明确规范化为 managed-copy",
              any(action.get("action") == "normalized"
                  and action.get("from") == "link"
                  and action.get("to") == "managed-copy"
                  for action in out.get("actions", [])))
    finally:
        _rm(root)


def test_managed_copy_tree_drift_is_recursive():
    print("【managed-copy 树：symlink / 空目录 / mode 漂移】")
    root = _mkrepo(markers=(".claude",))
    source = root / ".aidp/skills/demo-skill"
    (source / "references/empty").mkdir(parents=True)
    (source / "references/usage.md").write_text("usage\n", encoding="utf-8")
    try:
        _run(SYNC_PY, "--root", str(root), "--agents", "claude", "--mode", "copy")
        target = root / ".claude/skills/demo-skill"

        skill_file = target / "SKILL.md"
        skill_file.unlink()
        skill_file.symlink_to(source / "SKILL.md")
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude", "--check")
        check("后代文件 symlink → --check fail closed", rc == 2 and skill_file.is_symlink())
        shutil.rmtree(target)
        _run(SYNC_PY, "--root", str(root), "--agents", "claude", "--mode", "copy")

        shutil.rmtree(target / "references")
        (target / "references").symlink_to(source / "references", target_is_directory=True)
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude", "--check")
        check("后代目录 symlink → --check fail closed", rc == 2 and (target / "references").is_symlink())
        shutil.rmtree(target)
        _run(SYNC_PY, "--root", str(root), "--agents", "claude", "--mode", "copy")

        (target / "references/empty").rmdir()
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude", "--check")
        check("源空目录在目标缺失 → --check fail closed",
              rc == 2 and not (target / "references/empty").exists())
        shutil.rmtree(target)
        _run(SYNC_PY, "--root", str(root), "--agents", "claude", "--mode", "copy")

        (target / "references/extra-empty").mkdir()
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude", "--check")
        check("目标额外空目录 → --check fail closed",
              rc == 2 and (target / "references/extra-empty").is_dir())
        shutil.rmtree(target)
        _run(SYNC_PY, "--root", str(root), "--agents", "claude", "--mode", "copy")

        outside = Path(tempfile.mkdtemp())
        sentinel = outside / "sentinel"
        sentinel.write_text("outside\n", encoding="utf-8")
        (target / "SKILL.md").unlink()
        os.link(sentinel, target / "SKILL.md")
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude", "--check")
        check("目标 hardlink → --check fail closed 且外部字节不变",
              rc == 2 and sentinel.read_text(encoding="utf-8") == "outside\n")
        shutil.rmtree(outside, ignore_errors=True)
    finally:
        _rm(root)


def _nested_plugin(root, plugin_name, rel, frontmatter_name):
    plugin = root / ".aidp/plugins" / plugin_name
    (plugin / ".claude-plugin").mkdir(parents=True, exist_ok=True)
    (plugin / ".claude-plugin/plugin.json").write_text(
        json.dumps({"name": plugin_name}), encoding="utf-8")
    skill = plugin / "skills" / rel
    skill.mkdir(parents=True, exist_ok=True)
    (skill / "SKILL.md").write_text(
        f"---\nname: {frontmatter_name}\n---\n", encoding="utf-8")
    return skill


def test_nested_plugin_skill_conflicts_fail_closed():
    print("【嵌套插件 SKILL：frontmatter name 递归冲突预检】")

    root = _mkrepo(markers=(".codex",))
    try:
        (root / ".aidp/skills/demo-skill/SKILL.md").write_text(
            "---\nname: renamed-public-skill\n---\n", encoding="utf-8")
        plugin_skill = _nested_plugin(root, "demo-skill", "group/a", "plugin-contract")
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "codex")
        error = out.get("error", "")
        check("公共 SKILL 目录名与插件 namespace 重名 → 写入前 fail closed",
              rc == 2 and "demo-skill" in error
              and (root / ".aidp/skills/demo-skill").as_posix() in error
              and plugin_skill.parents[2].as_posix() in error
              and not (root / ".agents").exists()
              and not (root / ".codex/skills").exists())
    finally:
        _rm(root)

    root = _mkrepo(markers=(".codex",))
    try:
        _nested_plugin(root, "nested-plugin", "group/renamed-dir", "demo-skill")
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "codex")
        check("嵌套插件 SKILL 与公共 SKILL 重名 → fail closed",
              rc == 2 and "冲突" in out.get("error", "") and "demo-skill" in out.get("error", ""))
    finally:
        _rm(root)

    root = _mkrepo(markers=(".codex",))
    try:
        first = _nested_plugin(root, "nested-plugin", "group/a", "same-name")
        second = _nested_plugin(root, "nested-plugin", "other/b", "same-name")
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "codex")
        error = out.get("error", "")
        check("同插件嵌套 SKILL 重名 → 错误列出两来源",
              rc == 2 and first.as_posix() in error and second.as_posix() in error)
    finally:
        _rm(root)

    root = _mkrepo(markers=(".codex",))
    try:
        first = _nested_plugin(root, "plugin-a", "group/a", "cross-name")
        second = _nested_plugin(root, "plugin-b", "other/b", "cross-name")
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "codex")
        error = out.get("error", "")
        check("跨插件嵌套 SKILL 重名 → 错误列出两来源",
              rc == 2 and first.as_posix() in error and second.as_posix() in error)
    finally:
        _rm(root)

    root = _mkrepo(markers=(".codex",))
    try:
        _nested_plugin(root, "nested-plugin", "group/a", "sprint-dev")
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "codex")
        check("嵌套插件 SKILL 与命令重名 → fail closed",
              rc == 2 and "sprint-dev" in out.get("error", ""))
    finally:
        _rm(root)


def test_materialization_is_atomic_and_source_is_safe():
    print("【managed-copy 原子替换与源树安全】")
    root = _mkrepo(markers=(".claude",))
    source = root / ".aidp/skills/demo-skill"
    target = root / ".claude/skills/demo-skill"
    try:
        _run(SYNC_PY, "--root", str(root), "--agents", "claude", "--mode", "copy")
        before = {p.relative_to(target).as_posix(): p.read_bytes()
                  for p in target.rglob("*") if p.is_file() and not p.is_symlink()}
        (source / "SKILL.md").write_text("changed\n", encoding="utf-8")

        config = root / ".claude/probe.json"
        config.write_text("old\n", encoding="utf-8")
        # ★ 注入点必须跟着实现走：Plan.write_text 为了 Windows 上的 LF 确定性改用了 write_bytes，
        #   若这里仍 patch write_text，故障永远注入不进去 —— 本用例会变成空跑。
        #   fired 就是防这个的：注入没打中就直接判红，而不是"没抛异常 = 实现变好了"。
        original_write_bytes = Path.write_bytes
        fired = []
        def broken_text_stage(path, data, *args, **kwargs):
            if ".stage-" in path.name:
                fired.append(path.name)
                original_write_bytes(path, b"partial", *args, **kwargs)
                raise OSError("text stage probe")
            return original_write_bytes(path, data, *args, **kwargs)
        Path.write_bytes = broken_text_stage
        try:
            try:
                AS.Plan(root, True, "copy").write_text(config, "new\n")
                failed = False
            except OSError:
                failed = True
        finally:
            Path.write_bytes = original_write_bytes
        check("★ 文本 stage 故障注入真的打中了（没打中 = 本用例空跑）", bool(fired))
        check("文本 stage 写失败 → 旧文件字节保持",
              failed and config.read_text(encoding="utf-8") == "old\n")

        original_copytree = AS.shutil.copytree
        def broken_copytree(src, dst, **kwargs):
            Path(dst).mkdir(parents=True)
            (Path(dst) / "partial").write_text("partial", encoding="utf-8")
            raise OSError("copytree probe")
        AS.shutil.copytree = broken_copytree
        try:
            try:
                AS.Plan(root, True, "copy").link_dir(target, source)
                failed = False
            except OSError:
                failed = True
        finally:
            AS.shutil.copytree = original_copytree
        after = {p.relative_to(target).as_posix(): p.read_bytes()
                 for p in target.rglob("*") if p.is_file() and not p.is_symlink()}
        check("目录复制失败 → 旧实体树原样保留", failed and before == after)

        source_file = root / ".aidp/commands/sprint-dev.md"
        target_file = root / ".claude/commands/sprint-dev.md"
        old_bytes = target_file.read_bytes()
        source_file.write_text("changed command\n", encoding="utf-8")
        original_copy2 = AS.shutil.copy2
        def broken_copy2(src, dst, **kwargs):
            Path(dst).write_text("partial", encoding="utf-8")
            raise OSError("copy2 probe")
        AS.shutil.copy2 = broken_copy2
        try:
            try:
                AS.Plan(root, True, "copy").link_file(target_file, source_file)
                failed = False
            except OSError:
                failed = True
        finally:
            AS.shutil.copy2 = original_copy2
        check("文件复制失败 → 旧入口字节保持", failed and target_file.read_bytes() == old_bytes)

        for mutation in ("content", "mode", "type", "hardlink"):
            if source_file.is_dir():
                source_file.rmdir()
                source_file.write_text("source reset\n", encoding="utf-8")
            elif source_file.is_symlink() or source_file.stat().st_nlink != 1:
                source_file.unlink()
                source_file.write_text("source reset\n", encoding="utf-8")
            source_file.chmod(0o644)
            _run(SYNC_PY, "--root", str(root), "--agents", "claude", "--mode", "copy")
            old_bytes = target_file.read_bytes()
            old_mode = target_file.stat().st_mode & 0o777
            source_file.write_text(f"requested file {mutation}\n", encoding="utf-8")
            original_copy2 = AS.shutil.copy2
            sentinel = root / f"file-sentinel-{mutation}"
            sentinel.write_text("sentinel\n", encoding="utf-8")
            def mutate_file_after_copy(src, dst, _mutation=mutation, **kwargs):
                result = original_copy2(src, dst, **kwargs)
                src_path = Path(src)
                if _mutation == "content":
                    src_path.write_text("changed during file copy\n", encoding="utf-8")
                elif _mutation == "mode":
                    src_path.chmod((src_path.stat().st_mode & 0o777) ^ 0o100)
                elif _mutation == "type":
                    src_path.unlink()
                    src_path.mkdir()
                else:
                    src_path.unlink()
                    os.link(sentinel, src_path)
                return result
            AS.shutil.copy2 = mutate_file_after_copy
            try:
                try:
                    AS.Plan(root, True, "copy").link_file(target_file, source_file)
                    failed = False
                except SystemExit:
                    failed = True
            finally:
                AS.shutil.copy2 = original_copy2
            check(f"文件复制期间源 {mutation} 变化 → 拒绝替换并保留旧文件",
                  failed and target_file.read_bytes() == old_bytes
                  and (target_file.stat().st_mode & 0o777) == old_mode
                  and sentinel.read_text(encoding="utf-8") == "sentinel\n")

        before_marker = {p.relative_to(target).as_posix(): p.read_bytes()
                         for p in target.rglob("*") if p.is_file() and not p.is_symlink()}
        (source / "SKILL.md").write_text("marker requested change\n", encoding="utf-8")
        # ★ 同上：marker 落盘也已改走 write_bytes，注入点必须同步，否则本用例空跑。
        original_write_bytes = Path.write_bytes
        marker_fired = []
        def broken_marker(path, data, *args, **kwargs):
            if path.name == AS.GENERATED_FILE and ".stage-" in path.parent.name:
                marker_fired.append(path.name)
                raise OSError("marker probe")
            return original_write_bytes(path, data, *args, **kwargs)
        Path.write_bytes = broken_marker
        try:
            try:
                AS.Plan(root, True, "copy").link_dir(target, source)
                failed = False
            except OSError:
                failed = True
        finally:
            Path.write_bytes = original_write_bytes
        check("★ marker 故障注入真的打中了（没打中 = 本用例空跑）", bool(marker_fired))
        after = {p.relative_to(target).as_posix(): p.read_bytes()
                 for p in target.rglob("*") if p.is_file() and not p.is_symlink()}
        check("marker 写失败 → 旧实体树原样保留", failed and before_marker == after)

        for mutation in ("content", "mode", "type", "hardlink"):
            _run(SYNC_PY, "--root", str(root), "--agents", "claude", "--mode", "copy")
            old_tree = {p.relative_to(target).as_posix(): p.read_bytes()
                        for p in target.rglob("*") if p.is_file() and not p.is_symlink()}
            (source / "SKILL.md").write_text(
                f"requested change before {mutation}\n", encoding="utf-8")
            original_copytree = AS.shutil.copytree
            sentinel = root / f"sentinel-{mutation}"
            sentinel.write_text("sentinel\n", encoding="utf-8")
            def mutate_after_copy(src, dst, _mutation=mutation, **kwargs):
                result = original_copytree(src, dst, **kwargs)
                probe = Path(src) / "SKILL.md"
                if _mutation == "content":
                    probe.write_text("changed during copy\n", encoding="utf-8")
                elif _mutation == "mode":
                    probe.chmod((probe.stat().st_mode & 0o777) ^ 0o100)
                elif _mutation == "type":
                    probe.unlink()
                    probe.mkdir()
                else:
                    probe.unlink()
                    os.link(sentinel, probe)
                return result
            AS.shutil.copytree = mutate_after_copy
            try:
                try:
                    AS.Plan(root, True, "copy").link_dir(target, source)
                    failed = False
                except SystemExit:
                    failed = True
            finally:
                AS.shutil.copytree = original_copytree
            current = {p.relative_to(target).as_posix(): p.read_bytes()
                       for p in target.rglob("*") if p.is_file() and not p.is_symlink()}
            check(f"目录复制期间源 {mutation} 变化 → 拒绝替换并保留旧树",
                  failed and current == old_tree and sentinel.read_text(encoding="utf-8") == "sentinel\n")
            if mutation in ("type", "hardlink"):
                probe = source / "SKILL.md"
                if probe.is_dir():
                    probe.rmdir()
                else:
                    probe.unlink()
                probe.write_text("changed\n", encoding="utf-8")

        _run(SYNC_PY, "--root", str(root), "--agents", "claude", "--mode", "copy")
        old_tree = {p.relative_to(target).as_posix(): p.read_bytes()
                    for p in target.rglob("*") if p.is_file() and not p.is_symlink()}
        (source / "SKILL.md").write_text("previous path probe\n", encoding="utf-8")
        original_replace = AS.os.replace
        observations = []
        def windows_style_replace(src, dst):
            src_path, dst_path = Path(src), Path(dst)
            observations.append((src_path, dst_path, os.path.lexists(dst_path)))
            if src_path.name.startswith(f".{target.name}.stage-"):
                raise OSError("install probe")
            return original_replace(src, dst)
        AS.os.replace = windows_style_replace
        try:
            try:
                AS.Plan(root, True, "copy").link_dir(target, source)
                failed = False
            except OSError:
                failed = True
        finally:
            AS.os.replace = original_replace
        current = {p.relative_to(target).as_posix(): p.read_bytes()
                   for p in target.rglob("*") if p.is_file() and not p.is_symlink()}
        first_previous = next((item for item in observations if item[0] == target), None)
        check("目录 previous 在移动前不存在且安装失败可回滚",
              failed and first_previous is not None and first_previous[2] is False
              and current == old_tree)
    finally:
        _rm(root)

    for kind in ("file-symlink", "dir-symlink", "hardlink", "fifo"):
        root = _mkrepo(markers=(".claude",))
        outside = Path(tempfile.mkdtemp())
        sentinel = outside / "sentinel"
        sentinel.write_text("outside\n", encoding="utf-8")
        try:
            skill = root / ".aidp/skills/demo-skill"
            if kind == "file-symlink":
                (skill / "SKILL.md").unlink()
                (skill / "SKILL.md").symlink_to(sentinel)
            elif kind == "dir-symlink":
                (skill / "references").symlink_to(outside, target_is_directory=True)
            elif kind == "hardlink":
                os.link(sentinel, skill / "hard-linked.txt")
            else:
                os.mkfifo(skill / "nonregular.fifo")
            rc, _, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude")
            check(f"源树 {kind} → preflight fail closed 且零写入",
                  rc == 2 and sentinel.read_text(encoding="utf-8") == "outside\n"
                  and not (root / ".claude/skills/demo-skill").exists()
                  and not (root / ".claude/commands").exists())
        finally:
            _rm(root)
            shutil.rmtree(outside, ignore_errors=True)


def test_native_runtime_ancestors_must_be_real():
    print("【原生 runtime 祖先：从项目根逐级拒绝 symlink】")
    root = _mkrepo(markers=())
    outside = Path(tempfile.mkdtemp())
    try:
        shutil.copytree(root / ".aidp", outside / "aidp")
        shutil.rmtree(root / ".aidp")
        (root / ".aidp").symlink_to(outside / "aidp", target_is_directory=True)
        try:
            AS._validate_material_path(root, root / ".aidp/skills/demo-skill", expect_dir=True)
            rejected = False
        except SystemExit:
            rejected = True
        check("根 .aidp runtime 自身为 symlink → 复制前拒绝",
              rejected and not (root / ".claude").exists())
    finally:
        _rm(root)
        shutil.rmtree(outside, ignore_errors=True)

    for runtime_rel, linked_rel in ((".agents", ".agents"), (".claude", ".claude")):
        root = _mkrepo(markers=())
        outside = Path(tempfile.mkdtemp())
        try:
            shutil.rmtree(root / linked_rel, ignore_errors=True)
            (outside / "aidp").mkdir()
            shutil.copytree(root / ".aidp", outside / "aidp", dirs_exist_ok=True)
            (root / ".aidp").rename(root / ".aidp-backup")
            (root / linked_rel).symlink_to(outside, target_is_directory=True)
            script = root / runtime_rel / "scripts/agent_sync.py"
            script.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(REPO / ".aidp/scripts/agent_sync.py", script)
            shutil.copy2(REPO / ".aidp/scripts/aidp_runtime.py", script.parent / "aidp_runtime.py")
            shutil.copy2(REPO / ".aidp/scripts/agent_env.py", script.parent / "agent_env.py")
            sentinel = outside / "sentinel"
            sentinel.write_text("outside\n", encoding="utf-8")
            env = _clean_env(AIDP_PROJECT_ROOT=str(root), AIDP_HOME=str(root / runtime_rel))
            cp = subprocess.run([sys.executable, str(script), "--root", str(root),
                                 "--agents", "codex"], capture_output=True, text=True, env=env)
            check(f"{linked_rel} symlink 祖先 → fail closed 且外部不变",
                  cp.returncode != 0 and sentinel.read_text(encoding="utf-8") == "outside\n"
                  and not (root / ".codex/skills").exists())
        finally:
            _rm(root)
            shutil.rmtree(outside, ignore_errors=True)


def test_legacy_symlink_cleanup_is_lexically_contained():
    print("【legacy symlink：词法 containment 与保守清理】")
    root = Path(tempfile.mkdtemp())
    try:
        destination = root / ".claude/commands/x.md"
        destination.parent.mkdir(parents=True)
        cases = (
            ("../../.aidp/commands/x.md", True),
            ("../../.aidp/commands/../commands/missing.md", True),
            ("../../not.aidp/commands/x.md", False),
            (str(Path(tempfile.gettempdir()) / ".aidp/commands/x.md"), False),
            ("../../../outside/.aidp/commands/x.md", False),
        )
        results = []
        for raw, expected in cases:
            if os.path.lexists(destination):
                destination.unlink()
            destination.symlink_to(raw)
            results.append(AS.cleanup_legacy_link_is_generated(root, destination) == expected)
        check("仅项目内精确旧 commands/skills/plugins 子树视为生成链接", all(results))
    finally:
        # ⛔ root 本身就是 mkdtemp：不能走 `_rm`（删 parent），否则会删掉系统临时目录
        shutil.rmtree(root, ignore_errors=True)


def test_user_edits_are_not_overwritten():
    print("【受管入口：用户改动与旧账本必须 fail closed】")
    for change in ("extra", "content", "mode", "root-mode", "legacy-marker", "corrupt-marker"):
        root = _mkrepo(markers=(".claude",))
        try:
            _run(SYNC_PY, "--root", str(root), "--agents", "claude", "--mode", "copy")
            skill = root / ".claude/skills/demo-skill"
            marker = skill / AS.GENERATED_FILE
            if change == "extra":
                (skill / "user.md").write_text("mine\n", encoding="utf-8")
                protected = skill / "user.md"
            elif change == "content":
                protected = skill / "SKILL.md"
                protected.write_text("edited\n", encoding="utf-8")
            elif change == "mode":
                protected = skill / "SKILL.md"
                protected.chmod((protected.stat().st_mode & 0o777) ^ 0o100)
            elif change == "root-mode":
                protected = skill
                skill.chmod((skill.stat().st_mode & 0o777) ^ 0o100)
            else:
                marker.write_text("directory-copy\n" if change == "legacy-marker" else "{bad json",
                                  encoding="utf-8")
                protected = skill / "SKILL.md"
                if change == "legacy-marker":
                    protected.write_text("edited legacy\n", encoding="utf-8")
            old_bytes = protected.read_bytes() if protected.is_file() else b""
            old_mode = protected.stat().st_mode & 0o777
            (root / ".aidp/skills/demo-skill/SKILL.md").write_text("new source\n", encoding="utf-8")
            rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude")
            check(f"目录 {change} → 拒绝覆盖且原样保留",
                  rc == 2 and "冲突" in out.get("error", "")
                  and (protected.read_bytes() if protected.is_file() else b"") == old_bytes
                  and (protected.stat().st_mode & 0o777) == old_mode)
        finally:
            _rm(root)

    root = _mkrepo(markers=(".claude",))
    try:
        _run(SYNC_PY, "--root", str(root), "--agents", "claude")
        target = root / ".claude/skills/demo-skill"
        added = target / "user-added.md"
        added.write_text("mine\n", encoding="utf-8")
        shutil.rmtree(root / ".aidp/skills/demo-skill")
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude")
        check("源删除时受管目录有用户追加 → 拒绝清理并保留",
              rc == 2 and "冲突" in out.get("error", "") and added.is_file())
    finally:
        _rm(root)

    for change in ("content", "mode", "legacy-ledger"):
        root = _mkrepo(markers=(".claude",))
        try:
            _run(SYNC_PY, "--root", str(root), "--agents", "claude", "--mode", "copy")
            cmd = root / ".claude/commands/sprint-dev.md"
            if change == "content":
                cmd.write_text("user command\n", encoding="utf-8")
            elif change == "mode":
                cmd.chmod((cmd.stat().st_mode & 0o777) ^ 0o100)
            else:
                ledger = root / ".claude/commands/.aidp-generated"
                ledger.write_text('["sprint-dev.md", "version.md"]\n', encoding="utf-8")
                cmd.write_text("edited with old ledger\n", encoding="utf-8")
            old_bytes = cmd.read_bytes()
            old_mode = cmd.stat().st_mode & 0o777
            (root / ".aidp/commands/sprint-dev.md").write_text("new source\n", encoding="utf-8")
            rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude")
            check(f"单文件命令 {change} → 拒绝覆盖且保留",
                  rc == 2 and "冲突" in out.get("error", "")
                  and cmd.read_bytes() == old_bytes and (cmd.stat().st_mode & 0o777) == old_mode)
        finally:
            _rm(root)


def test_plugin_and_codex_generated_edits_fail_closed():
    print("【插件与 Codex 命令：受管目录用户改动保护】")
    for relative in (".claude/plugins/chrome-devtools-mcp",
                     ".agents/skills/chrome-devtools-mcp",
                     ".codex/skills/aidp/sprint-dev"):
        root = _mkrepo(markers=(".claude", ".codex", ".dsh"))
        try:
            _add_browser_plugin(root)
            _run(SYNC_PY, "--root", str(root), "--agents", "claude,codex,dsh")
            target = root / relative
            extra = target / "user-added.md"
            extra.write_text("mine\n", encoding="utf-8")
            rc, out, _, _ = _run(SYNC_PY, "--root", str(root),
                                  "--agents", "claude,codex,dsh")
            check(f"{relative} 用户追加文件 → fail closed 保留",
                  rc == 2 and "冲突" in out.get("error", "")
                  and extra.read_text(encoding="utf-8") == "mine\n")
        finally:
            _rm(root)


def test_legacy_ledgers_upgrade_only_when_unmodified():
    print("【旧账本：仅原样内容可升级到摘要清单】")
    root = _mkrepo(markers=(".claude",))
    try:
        _run(SYNC_PY, "--root", str(root), "--agents", "claude", "--mode", "copy")
        skill = root / ".claude/skills/demo-skill"
        (skill / AS.GENERATED_FILE).write_text("directory-copy\n", encoding="utf-8")
        commands = root / ".claude/commands"
        (commands / AS.GENERATED_FILE).write_text(
            '["sprint-dev.md", "version.md"]\n', encoding="utf-8")
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude")
        skill_marker = json.loads((skill / AS.GENERATED_FILE).read_text(encoding="utf-8"))
        command_marker = json.loads((commands / AS.GENERATED_FILE).read_text(encoding="utf-8"))
        check("未修改旧目录和命令账本正常升级",
              rc == 0 and skill_marker.get("schema") == "aidp.adapter/v1"
              and command_marker.get("schema") == "aidp.commands/v1")
        (root / ".aidp/skills/demo-skill/SKILL.md").write_text("new source\n", encoding="utf-8")
        (root / ".aidp/commands/sprint-dev.md").write_text("new command\n", encoding="utf-8")
        rc, _, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude")
        check("受管源正常更新且保持新账本", rc == 0 and
              "new source" in (skill / "SKILL.md").read_text(encoding="utf-8")
              and "new command" in (commands / "sprint-dev.md").read_text(encoding="utf-8"))
        (commands / "sprint-dev.md").write_text("edited after source removal\n", encoding="utf-8")
        (root / ".aidp/commands/sprint-dev.md").unlink()
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude")
        check("源删除时仍校验本地命令并保留修改",
              rc == 2 and "冲突" in out.get("error", "")
              and (commands / "sprint-dev.md").read_text(encoding="utf-8")
              == "edited after source removal\n")
    finally:
        _rm(root)


def test_hook_command_shell_probe_behaviour():
    """在真实 shell 中执行生成的 hook 命令：商店占位 / 过旧解释器 / 缺失 / 正常，stdin 与退出码保持。"""
    print("【hook 命令：shell 实跑探测（stub rc49 / 旧版 / 缺失 / 正常，stdin 不被消费）】")
    bash = shutil.which("bash")
    if not bash or os.name == "nt":
        print("  ⏭ 跳过：本机无 POSIX bash（Windows 真机需在 Git Bash 下另行验证）")
        return
    def check3(name, cond, detail=None):
        check(name, bool(cond))
        if not cond:
            print('    detail:', detail)

    tmp = Path(tempfile.mkdtemp())
    try:
        hook = tmp / "proj/.claude/hooks/echo-hook.py"
        hook.parent.mkdir(parents=True)
        hook.write_text("import os, sys\ndata = sys.stdin.read()\n"
                        "sys.stdout.write('utf8=%d env=%s data=%s 中文\\n' % (sys.flags.utf8_mode, os.environ.get('PYTHONUTF8'), data.strip()))\n"
                        "sys.stderr.write('kept-stderr\\n')\nsys.exit(7)\n", encoding="utf-8")
        real = tmp / "real"; real.mkdir()
        (real / "python3").symlink_to(sys.executable)
        stub = tmp / "stub"; stub.mkdir()
        (stub / "python3").write_text("#!/bin/sh\nexit 49\n"); (stub / "python3").chmod(0o755)
        old = tmp / "old"; old.mkdir()
        (old / "python3").write_text("#!/bin/sh\nfor a in \"$@\"; do case \"$a\" in *version_info*) exit 1;; esac; done\n"
                                     "exec \"" + sys.executable + "\" \"$@\"\n")
        (old / "python3").chmod(0o755)
        cmd = AS._hook_cmd("claude").replace("$CLAUDE_PROJECT_DIR/.claude/hooks/autopilot-stop-guard.py",
                                             "$CLAUDE_PROJECT_DIR/.claude/hooks/echo-hook.py")
        base = "/usr/bin:/bin"

        def run(path):
            env = dict(os.environ, PATH=path, CLAUDE_PROJECT_DIR=str(tmp / "proj"))
            return subprocess.run([bash, "-c", cmd], input='{"x":"中文"}\n', capture_output=True,
                                  text=True, encoding="utf-8", env=env, timeout=60)

        ok = run(f"{real}:{base}")
        check3("正常解释器：stdin 原样到达 hook 且 UTF-8 模式开启（-X utf8 与 PYTHONUTF8 均生效）",
               "utf8=1 env=1 data={\"x\":\"中文\"}" in ok.stdout, ok.stdout)
        check3("正常解释器：hook 退出码 7 与 stderr 原样保留", ok.returncode == 7 and "kept-stderr" in ok.stderr, (ok.returncode, ok.stderr))
        stubbed = run(f"{stub}:{real}:{base}")
        check3("商店占位 rc49 前置时仍选中后续真解释器", stubbed.returncode == 7 and "utf8=1" in stubbed.stdout, (stubbed.returncode, stubbed.stderr))
        oldpy = run(f"{old}:{real}:{base}")
        check3("过旧解释器前置时跳过并选中有效解释器", oldpy.returncode == 7, (oldpy.returncode, oldpy.stderr))
        # PATH 边界：空项（= 当前目录）不被执行；含通配字符与空格/中文的目录名正确；相对目录按 cwd 解析
        spaced = tmp / "with space 中文"; spaced.mkdir(); (spaced / "python3").symlink_to(sys.executable)
        glob_dir = tmp / "glob*[x]"; glob_dir.mkdir(); (glob_dir / "python3").symlink_to(sys.executable)
        cwd_only = tmp / "cwdpy"; cwd_only.mkdir(); (cwd_only / "python3").write_text("#!/bin/sh\nexit 99\n"); (cwd_only / "python3").chmod(0o755)
        for label, path in (("空项在前", f":{spaced}:{base}"), ("通配目录在前", f"{glob_dir}:{base}"),
                            ("含空格与中文的目录", f"{stub}:{spaced}:{base}")):
            got = run(path)
            check3(f"PATH 边界：{label} → 选中有效解释器", got.returncode == 7 and "utf8=1" in got.stdout, (label, got.returncode, got.stderr))
        cwd_run = subprocess.run([bash, "-c", cmd], input='{}\n', capture_output=True, text=True, encoding="utf-8",
                                 env=dict(os.environ, PATH=f"::{base}", CLAUDE_PROJECT_DIR=str(tmp / "proj")),
                                 cwd=str(cwd_only), timeout=60)
        check3("PATH 空项不执行当前目录里的 python3（cwd 下的占位脚本返回 99 不被选中）", cwd_run.returncode == 7, (cwd_run.returncode, cwd_run.stderr))
        none = run(f"{stub}:/nonexistent-aidp-dir")
        check3("无可用解释器：stderr 给出明确原因且非零退出", none.returncode != 0 and "找不到可用的 Python 3.9+" in none.stderr,
              (none.returncode, none.stderr))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_legacy_hook_command_is_rewritten_in_place():
    print("【hook 命令：旧 command -v 写法原地升级，不重复挂载】")
    legacy = LEGACY_PY_LAUNCHER + ' "$CLAUDE_PROJECT_DIR/.claude/hooks/autopilot-stop-guard.py"'
    data = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": legacy},
                                          {"type": "command", "command": "echo user-own"}]}]}}
    merged = AS._merge_stop_hook(data, AS._hook_cmd("claude"), None)
    cmds = [h["command"] for g in merged["hooks"]["Stop"] for h in g["hooks"]]
    check("旧写法被识别为托管并原地改写", cmds == [PY_LAUNCHER + ' "$CLAUDE_PROJECT_DIR/.claude/hooks/autopilot-stop-guard.py"', "echo user-own"])
    check("外部同名脚本不被当作托管", AS._is_managed_stop_hook("python3 /opt/user/hooks/autopilot-stop-guard.py") is False)


def test_hook_interpreter_fallback():
    print("【hook 命令：解释器自动选择（python3 优先，退回 python）】")
    for agent in ("claude", "codex", "dsh"):
        for label, cmd in (("Stop", AS._hook_cmd(agent)), ("PreToolUse", AS._pretool_cmd(agent))):
            check(f"{agent} {label}：命令以运行时解释器选择开头", cmd.startswith(PY_LAUNCHER + " "))
            check(f"{agent} {label}：不再写死 python3", not cmd.startswith("python3 "))
    root = Path(tempfile.mkdtemp()) / "demo-app"
    root.mkdir()
    try:
        old_forms = (
            'python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/autopilot-stop-guard.py"',
            'python3 "${PWD}/.agents/hooks/autopilot-stop-guard.py" --agent codex',
            'python "$CLAUDE_PROJECT_DIR/.claude/hooks/autopilot-stop-guard.py"',
        )
        for command in old_forms:
            check(f"旧写法仍识别为托管 Stop hook：{command}", AS._is_managed_stop_hook(command, root))
        check("新写法识别为托管 Stop hook", all(AS._is_managed_stop_hook(AS._hook_cmd(a), root)
                                            for a in ("claude", "codex", "dsh")))
        check("新写法识别为托管 PreToolUse hook", all(AS._is_managed_pretool_hook(AS._pretool_cmd(a), root)
                                                for a in ("claude", "codex")))
        external = (
            PY_LAUNCHER + ' "$CLAUDE_PROJECT_DIR/../outside/.claude/hooks/autopilot-stop-guard.py"',
            PY_LAUNCHER + " /opt/user-tools/.claude/hooks/autopilot-stop-guard.py",
            "node " + AS._hook_rel("claude"),
            '"$(command -v ruby)" "$CLAUDE_PROJECT_DIR/.claude/hooks/autopilot-stop-guard.py"',
        )
        for command in external:
            check(f"外部同名/异解释器不认托管：{command}", not AS._is_managed_stop_hook(command, root))

        # 旧项目升级：旧 python3 写法原地改写，不重复挂载，用户自建 hook 保留
        user = {"type": "command", "command": "python3 tools/notify.py"}
        settings = {"hooks": {
            "Stop": [{"hooks": [{"type": "command", "command": old_forms[0]}, user]}],
            "PreToolUse": [{"matcher": "Bash", "hooks": [
                {"type": "command", "command": 'python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/pretool-guard.py"'}]}]}}
        merged = AS._merge_stop_hook(json.loads(json.dumps(settings)), AS._hook_cmd("claude"), root)
        merged = AS._merge_pretool_hook(merged, AS._pretool_cmd("claude"), AS.PRETOOL_MATCHER["claude"], root)
        stop_cmds = [h["command"] for g in merged["hooks"]["Stop"] for h in g["hooks"]]
        pre_cmds = [h["command"] for g in merged["hooks"]["PreToolUse"] for h in g["hooks"]]
        check("升级：Stop 旧写法原地改写且不重复", stop_cmds == [AS._hook_cmd("claude"), user["command"]])
        check("升级：PreToolUse 旧写法原地改写且不重复", pre_cmds == [AS._pretool_cmd("claude")])
        again = AS._merge_stop_hook(json.loads(json.dumps(merged)), AS._hook_cmd("claude"), root)
        again = AS._merge_pretool_hook(again, AS._pretool_cmd("claude"), AS.PRETOOL_MATCHER["claude"], root)
        check("新写法再次合并幂等", again == merged)
    finally:
        _rm(root)


def test_hook_command_runs_with_only_python_on_path():
    print("【hook 命令：PATH 只有 python（无 python3）时真能执行】")
    base = Path(tempfile.mkdtemp())
    try:
        bin_dir = base / "bin"
        bin_dir.mkdir()
        (bin_dir / "python").symlink_to(sys.executable)
        sh = shutil.which("sh") or "/bin/sh"
        for agent in ("claude", "codex"):
            root = base / f"proj-{agent}"
            for rel in (AS._hook_rel(agent), f"{AS.AGENT_RUNTIME_HOME[agent]}/hooks/pretool-guard.py"):
                target = root / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("import sys\nprint('HOOK-OK', sys.argv[1:])\n", encoding="utf-8")
            env = {"PATH": str(bin_dir), "CLAUDE_PROJECT_DIR": str(root)}
            for label, cmd in (("Stop", AS._hook_cmd(agent)), ("PreToolUse", AS._pretool_cmd(agent))):
                cp = subprocess.run([sh, "-c", cmd], cwd=str(root), env=env, capture_output=True, text=True,
                                    timeout=30)
                check(f"{agent} {label}：仅 python 环境下可执行", cp.returncode == 0 and "HOOK-OK" in cp.stdout)
        (bin_dir / "python3").symlink_to(sys.executable)
        (bin_dir / "python").unlink()
        cp = subprocess.run([sh, "-c", AS._hook_cmd("claude")], cwd=str(base / "proj-claude"),
                            env={"PATH": str(bin_dir), "CLAUDE_PROJECT_DIR": str(base / "proj-claude")},
                            capture_output=True, text=True, timeout=30)
        check("仅 python3 环境下同样可执行", cp.returncode == 0 and "HOOK-OK" in cp.stdout)
    finally:
        shutil.rmtree(base, ignore_errors=True)    # ⛔ 不用 _rm：它删的是 parent，base 本身就是 mkdtemp 的顶层


def test_prompt_hook_request_id_wiring():
    print("【UserPromptSubmit hook：消息级 request_id 注入的三端装配】")
    root = _mkrepo(markers=(".claude", ".codex", ".dsh"), pretool=True, prompt=True)
    try:
        user_prompt = {"type": "command", "command": "python3 tools/my-prompt-hook.py"}
        settings = {"hooks": {"UserPromptSubmit": [{"hooks": [user_prompt]}]}}
        (root / ".claude/settings.json").write_text(json.dumps(settings), encoding="utf-8")
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude,codex,dsh")
        claude = json.loads(_read(root / ".claude/settings.json"))["hooks"]["UserPromptSubmit"]
        codex = json.loads(_read(root / ".codex/hooks.json"))["hooks"]["UserPromptSubmit"]
        dsh = json.loads(_read(root / ".dsh/hooks.json"))["hooks"]
        check("Claude：保留用户自建 UserPromptSubmit 并追加托管 hook",
              rc == 0 and claude[0] == {"hooks": [user_prompt]}
              and claude[1] == {"hooks": [{"type": "command", "command":
                                           PY_LAUNCHER + ' "$CLAUDE_PROJECT_DIR/.claude/hooks/request-id-inject.py"'}]})
        check("Codex：UserPromptSubmit 命令带 --agent codex 且指向共享运行根",
              codex == [{"hooks": [{"type": "command", "command":
                                    PY_LAUNCHER + ' "${PWD}/.agents/hooks/request-id-inject.py" --agent codex'}]}])
        check("DSH：契约未证实 → 不写 UserPromptSubmit，Stop 照常", "UserPromptSubmit" not in dsh and "Stop" in dsh)
        check("DSH：notes 如实说明无消息级 request_id 且授权不放宽",
              any("UserPromptSubmit" in n and "UNAUTHORIZED" in n for n in out.get("notes", [])))
        before = {p: _read(root / p) for p in (".claude/settings.json", ".codex/hooks.json", ".dsh/hooks.json")}
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude,codex,dsh", "--check")
        check("重复运行无漂移（不重复追加）", rc == 0 and out["drift"] is False
              and before == {p: _read(root / p) for p in before})
        # 旧写死 python3 的托管写法 → 原地改写，不重复
        (root / ".claude/settings.json").write_text(json.dumps({"hooks": {"UserPromptSubmit": [{"hooks": [
            {"type": "command", "command": 'python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/request-id-inject.py"'}]}]}}),
            encoding="utf-8")
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude")
        groups = json.loads(_read(root / ".claude/settings.json"))["hooks"]["UserPromptSubmit"]
        check("旧 python3 写法原地改写为解释器自动选择写法", rc == 0 and len(groups) == 1
              and groups[0]["hooks"][0]["command"] == AS._prompt_cmd("claude"))
        check("外部同名脚本不被认作托管",
              not AS._is_managed_prompt_hook("python3 /opt/x/.claude/hooks/request-id-inject.py")
              and not AS._is_managed_prompt_hook("python3 tools/request-id-inject.py"))
    finally:
        _rm(root)
    root = _mkrepo(markers=(".claude",), prompt=False)
    try:
        rc, out, _, _ = _run(SYNC_PY, "--root", str(root), "--agents", "claude")
        check("hook 源文件缺席（旧运行包）→ 不写 UserPromptSubmit",
              rc == 0 and "UserPromptSubmit" not in json.loads(_read(root / ".claude/settings.json"))["hooks"])
    finally:
        _rm(root)


def test_request_id_inject_hook_script():
    print("【request-id-inject.py：每条消息一个新 id，落盘并输出上下文】")
    hook = os.path.join(os.path.dirname(SCRIPTS), "hooks", "request-id-inject.py")
    root = Path(tempfile.mkdtemp())
    try:
        (root / "memory").mkdir()
        ids = {}
        req_dir = root / "memory/.aidp/requests"

        def run_hook(session, prompt="你好"):
            return subprocess.run([sys.executable, hook], input=json.dumps({"session_id": session, "prompt": prompt}),
                                  capture_output=True, text=True, cwd=str(root),
                                  env=_clean_env(CLAUDE_PROJECT_DIR=str(root)), timeout=30)

        for session in ("sess-abcdef123456", "sess-abcdef123456", "sess-zz9988776655"):
            cp = run_hook(session)
            state = json.loads((req_dir / (session + ".json")).read_text(encoding="utf-8"))
            ids.setdefault(session, []).append(state["request_id"])
            check("退出 0，stdout 披露本轮 AIDP_REQUEST_ID，且不含 prompt 正文",
                  cp.returncode == 0 and f"AIDP_REQUEST_ID={state['request_id']}" in cp.stdout
                  and "你好" not in cp.stdout and "你好" not in json.dumps(state, ensure_ascii=False))
            check("request_id 带会话前缀（消息级格式）", state["request_id"].startswith("req-")
                  and state["session_id"] == session)
        first, second = ids["sess-abcdef123456"]
        check("同一会话两条消息 → 两个不同 id（不再拿会话 ID 充数）", first != second)
        check("A/B 交错：各会话记录互不覆盖（不再是单一 current-request.json）",
              not (root / "memory/.aidp/current-request.json").exists()
              and json.loads((req_dir / "sess-abcdef123456.json").read_text(encoding="utf-8"))["request_id"] == second
              and json.loads((req_dir / "sess-zz9988776655.json").read_text(encoding="utf-8"))["request_id"]
              == ids["sess-zz9988776655"][0])
        cp = run_hook("")
        check("无会话 id 时无法绑定：不落盘、不输出可引用的 AIDP_REQUEST_ID",
              cp.returncode == 0 and "AIDP_REQUEST_ID" not in cp.stdout and len(list(req_dir.glob("*.json"))) == 2)
        bare = Path(tempfile.mkdtemp())
        try:
            cp = subprocess.run([sys.executable, hook], input="{}", capture_output=True, text=True, cwd=str(bare),
                                env=_clean_env(CLAUDE_PROJECT_DIR=str(bare)), timeout=30)
            check("非 AIDP 项目（无 memory/）静默放行，不建目录、无输出",
                  cp.returncode == 0 and cp.stdout == "" and not (bare / "memory").exists())
        finally:
            shutil.rmtree(bare, ignore_errors=True)
        cp = subprocess.run([sys.executable, hook], input="not json{", capture_output=True, text=True,
                            cwd=str(root), env=_clean_env(CLAUDE_PROJECT_DIR=str(root)), timeout=30)
        check("坏输入永不阻断（exit 0）", cp.returncode == 0)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def main():
    test_agent_env()
    test_sync_all_agents_managed_copy()
    test_memory_migration_shapes()
    test_memory_migration_backs_up_and_keeps_queue_consistent()
    test_different_memory_bodies_fail_closed()
    test_memory_shell_comments_do_not_hide_rules()
    test_copy_mode_and_errors()
    test_user_stop_hook_with_same_basename_is_preserved()
    test_managed_stop_hook_path_boundaries()
    test_hook_interpreter_fallback()
    test_hook_command_shell_probe_behaviour()
    test_legacy_hook_command_is_rewritten_in_place()
    test_hook_command_runs_with_only_python_on_path()
    test_prompt_hook_request_id_wiring()
    test_request_id_inject_hook_script()
    test_pretool_hook_wiring_per_agent()
    test_pretool_hook_without_source_is_not_written()
    test_user_pretool_hooks_are_preserved()
    test_pretool_merge_unit_and_structure_errors()
    test_pretool_hook_from_native_runtime()
    test_sync_executes_from_native_runtime_without_root_aidp()
    test_native_runtime_managed_copy_contract()
    test_managed_copy_tree_drift_is_recursive()
    test_nested_plugin_skill_conflicts_fail_closed()
    test_materialization_is_atomic_and_source_is_safe()
    test_native_runtime_ancestors_must_be_real()
    test_legacy_symlink_cleanup_is_lexically_contained()
    test_user_edits_are_not_overwritten()
    test_legacy_ledgers_upgrade_only_when_unmodified()
    test_plugin_and_codex_generated_edits_fail_closed()
    print(f"\n══ 结果：{_passed} passed / {_failed} failed ══")
    return 1 if _failed else 0


if __name__ == "__main__":
    sys.exit(main())
