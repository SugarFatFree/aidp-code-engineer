#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""scaffold.py —— AIDP 脚手架主入口：init（空项目）/ migrate（已有项目改建）/ upgrade（脚手架版本升级）。

用法：
    python3 scaffold.py <root> --detect                       # 只探测，输出 JSON（模式 / Agent / 代码与输入扫描）
    python3 scaffold.py <root> [--mode auto|init|migrate|upgrade] [--version V0.1.0] [--user NAME]
                        [--agent claude,codex,dsh] [--adapter-mode link|copy] [--name-cn 中文名]
                        [--branch-policy current|new] [--visibility internal|public]
                        [--force] [--keep-backups N] [--keep-days N] [--no-agent-sync] [--json]

模式自动判定：项目根有 `.aidp/` → upgrade；无 `.aidp/` 但有代码 → migrate；否则 → init。

Agent 判定：项目根已有 `.claude/` `.codex/` `.dsh/` 之一或多者 → 按其装配；都没有 → `--agent`
→ 环境变量 `AIDP_AGENT` → 交互终端询问 → 默认 claude；并创建对应标记目录。
装配（入口、hook 接线、记忆文件形态）由目标项目的 `.aidp/scripts/agent_sync.py` 完成。

执行内容（三模式共用一条确定性流水线，差异只在已有内容的处置）：
  备份 → 目录骨架 → `.aidp/` 契约（版本门控 + 用户填充型保护 + 本地改动覆盖清单）→ `.aidp/scripts/`（字节不同即覆盖）
  → docs 范式文档与结构性 README（项目改过的进语义改写队列）→ memory 配置与模板
  → 根 README / env / .gitignore 托管区 → 项目记忆文件（按锚点确定性合并）
  → 脚手架 skill 自身受管安装到 Agent 可发现位（`.claude/skills/` 与 `.agents/skills/`）→ 导航 README 与 .gitkeep
  → 孤儿契约报告 → 版本戳（有语义改写待办时写 scaffold.pending）→ agent_sync 装配。
  任何覆盖已有文件的写入之前都先备份到 `.aidp-backup-<时间戳>/`。

退出码：0 完成（可能留有语义改写待办，见输出 `pending`）· 2 参数或环境错误
"""
import argparse
import errno
from contextlib import contextmanager
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import scaffold_lib as L  # noqa: E402
import scaffold_marker  # noqa: E402
import migrate  # noqa: E402
import runtime_layout  # noqa: E402

_runtime_scripts = (L.template_aidp() or L.BUNDLE_AIDP) / "scripts"
if not (_runtime_scripts / "vcs.py").is_file():
    _runtime_scripts = L.BUNDLE_AIDP / "scripts"
sys.path.insert(0, str(_runtime_scripts))
import vcs  # noqa: E402
import aidp_config  # noqa: E402
import agent_sync as agent_adapter  # noqa: E402

LEGACY_AIDP_DIR = ".aidp"
DISABLED_AGENT_MARK = ".aidp-agent-disabled"
KNOWN_AGENTS = ("claude", "codex", "dsh")
MARKER_DIRS = {"claude": ".claude", "codex": ".codex", "dsh": ".dsh"}
AGENT_ALIASES = {"claude-code": "claude", "claudecode": "claude", "deepseek": "dsh",
                 "deepseek-harness": "dsh", "openai-codex": "codex"}
EXEC_SUFFIX = {".py", ".sh"}
DSH_PLUGIN_PACKAGE = "github:SugarFatFree/dsh-agent-extension"
DSH_PLUGIN_NAME = "dsh-agent-extension"
DSH_COMMAND_PLUGIN = ("dsh", "plugin", "--profile", "web", "add", DSH_PLUGIN_PACKAGE)
DSH_PLUGIN_LIST_JSON = ("dsh", "plugin", "--profile", "web", "list", "--json")
DSH_PLUGIN_LIST = ("dsh", "plugin", "--profile", "web", "list")
DSH_PLUGIN_VERSION = ("dsh", "--version")
DSH_COMMAND_PLUGIN_RETRY = " ".join(DSH_COMMAND_PLUGIN)
DSH_COMMAND_PLUGIN_TIMEOUT = 120
DSH_PLUGIN_PROBE_TIMEOUT = 30
DSH_PLUGIN_DETAIL_LIMIT = 300
# 扩展状态取值；⛔ 「本进程调不起 dsh」不得推论成「扩展没装」。
DSH_STATE_READY = ("already-installed", "installed")
DSH_STATE_LABEL = {
    "already-installed": "已安装，本次未执行 add",
    "installed": "本次安装并复查命中",
    "not-installed": "add 返回 0 但清单未命中，按未装处理",
    "cli-unavailable": "本进程找不到 dsh，安装状态未验证（⛔ 不等于扩展缺失）",
    "unknown": "dsh 在但状态无从判断（⛔ 不等于扩展缺失）",
    "install-failed": "安装失败，见 WARN 与重试命令",
}

# 控制台状态记号：默认 emoji，main() 起手按实际 stdout 编码决定是否 ASCII 降级（GBK 控制台）。
MARKS = dict(L._CONSOLE_MARKS)

NAV_PURPOSES = {
    "产品提供": "产品方提供的原始输入（PRD、需求说明等）",
    "研发需求": "由 /sprint-requirements 生成的研发需求",
    "code": "原型代码（按模块）",
    "mockup": "高保真原型（图片 / PDF / 设计源文件）",
    "sql": "SQL 脚本（增量轨 / 全量轨）",
    "配置文件": "配置产物（增量轨 / 全量轨）",
    "部署流程": "操作说明（仅确需时）",
    "增量": "增量轨：已有环境升级所需的变更",
    "全量": "全量轨：从零搭建所需的完整产物",
    "研发自测": "研发自测方案与用例（dev-manual-testcase 生成）",
    "正式用例": "测试人员提供的正式用例",
    "sprints": "Sprint 归档（/sprint-close 写入）",
    "detail": "详细设计（按版本隔离）",
    "tools": "跨版本运维 / 一次性工具归档",
    "frontend": "前端子项目",
    "backend": "后端子项目",
}


class Report:
    def __init__(self, journal=None):
        self.actions, self.warnings, self.notes = [], [], []
        self.journal = journal
        # ★ 升级期「本地改过、又被新版覆盖」的契约（相对项目根的 posix 路径）。
        #   由 `note_overwrite()` 在覆盖点登记，最终进输出 `local_overwritten` —— 用户要知道
        #   自己改过的东西被谁替换了、从哪个备份取回。⛔ 恒空列表会让「没有本地改动」与
        #   「有改动但没统计」在输出上同形。
        self.local_overwritten = []
        # 孤儿契约（项目里有、当前脚手架已不提供）：只报告不删除。
        self.orphans = []
        # 覆盖升级整包替换时被一并删掉的旧契约（上一版 manifest 有、新版没有）：
        # removed_contracts = 用户没改过；removed_modified = 用户改过（原文只在备份里）。
        self.removed_contracts = []
        self.removed_modified = []
        # 同版本（fill）升级时，bundle 里有、已装 manifest 未登记的门控契约（按设计不补）。
        self.unregistered_gated_additions = []

    def act(self, op, path, why=""):
        self.actions.append({"op": op, "path": path, "why": why})

    def warn(self, msg):
        self.warnings.append(msg)

    def note(self, msg):
        self.notes.append(msg)

    def note_overwrite(self, rel):
        """登记一份**本地改过、即将被新版覆盖**的契约（去重、保持首次出现顺序）。"""
        rel = str(rel).replace(os.sep, "/")
        if rel not in self.local_overwritten:
            self.local_overwritten.append(rel)


# ── 通用写入 ────────────────────────────────────────────────────────────────
def write_if_diff(dst: Path, data: bytes) -> bool:
    if dst.is_file() and not dst.is_symlink() and dst.read_bytes() == data:
        return False
    with L.file_mutation(dst):
        if dst.is_symlink():
            dst.unlink()
        _mkdir(dst.parent, parents=True, exist_ok=True)
        dst.write_bytes(data)
        if dst.suffix in EXEC_SUFFIX:
            dst.chmod(0o755)
    return True


def _mkdir(path: Path, **kwargs):
    if path.is_dir():
        return
    with L.file_mutation(path):
        path.mkdir(**kwargs)


def rel_of(root: Path, p: Path) -> str:
    return p.relative_to(root).as_posix()


# ── 探测 ────────────────────────────────────────────────────────────────────
def detect_mode(root: Path):
    if (root / ".aidp").is_dir():
        return "upgrade", "项目根已有 .aidp/"
    if any((root / home / runtime_layout.RUNTIME_MANIFEST).is_file()
           for home in runtime_layout.RUNTIME_HOME.values()):
        return "upgrade", "项目已有 Agent 原生运行包"
    if migrate.has_code(root):
        return "migrate", "检测到已有代码"
    return "init", "未检测到 .aidp/ 与代码"


def parse_agents(text: str) -> list:
    out = []
    for part in (text or "").split(","):
        n = AGENT_ALIASES.get(part.strip().lower(), part.strip().lower())
        if not n:
            continue
        if n not in KNOWN_AGENTS:
            raise ValueError(f"未知 Agent：{part.strip()}（可选 {', '.join(KNOWN_AGENTS)}）")
        if n not in out:
            out.append(n)
    return out


def marker_agents(root: Path) -> list:
    return [a for a in KNOWN_AGENTS if (root / MARKER_DIRS[a]).is_dir()]


def resolve_agents(root: Path, arg: str, interactive: bool):
    if any((root / home / runtime_layout.RUNTIME_MANIFEST).is_file()
           for home in runtime_layout.RUNTIME_HOME.values()):
        active = []
        if (root / runtime_layout.RUNTIME_HOME["claude"] / runtime_layout.RUNTIME_MANIFEST).is_file():
            active.append("claude")
        codex = root / ".codex/skills/aidp"
        if codex.is_dir() and any(path.is_file() for path in codex.glob("*/SKILL.md")):
            active.append("codex")
        if (root / ".dsh/commands/.aidp-generated").is_file():
            active.append("dsh")
        for agent in marker_agents(root):
            if agent not in active and not (root / MARKER_DIRS[agent] / DISABLED_AGENT_MARK).is_file():
                active.append(agent)
        if active:
            return [agent for agent in KNOWN_AGENTS if agent in active], "runtime"
    markers = marker_agents(root)
    if markers:
        return markers, "markers"
    if arg and parse_agents(arg):
        return parse_agents(arg), "argument"
    env = os.environ.get("AIDP_AGENT", "").strip()
    if env and parse_agents(env):
        return parse_agents(env), "env"
    if interactive and sys.stdin.isatty():
        ans = input("选择要装配的 AI 编码 Agent（claude / codex / dsh，可逗号分隔多选，回车 = claude）：").strip()
        if parse_agents(ans):
            return parse_agents(ans), "prompt"
    return ["claude"], "default"


def read_project_cfg(root: Path) -> dict:
    out = {}
    text = L.read_text(root / "memory/aidp-config.yaml")
    in_sec = False
    for ln in text.splitlines():
        if ln and ln[:1] not in (" ", "\t", "#"):
            in_sec = ln.strip().startswith("project:")
            continue
        m = re.match(r"^\s+(name|name_cn)\s*:\s*(.*?)\s*$", ln) if in_sec else None
        if m:
            v = m.group(2).split(" #")[0].strip().strip('"\'')
            if v and "{{" not in v:
                out[m.group(1)] = v
    return out


def guess_version(root: Path):
    for name in ("AGENTS.md", "CLAUDE.md"):
        m = re.search(r"当前版本\*\*[：:]\s*(V\d+\.\d+(?:\.\d+)?)", L.read_text(root / name))
        if m:
            return m.group(1)
    return None


def detect(root: Path) -> dict:
    mode, reason = detect_mode(root)
    env = os.environ.get("AIDP_AGENT", "").strip()
    cfg = read_project_cfg(root)
    policy = aidp_config.branch_policy(root)
    visibility = aidp_config.project_visibility(root)
    recovery = native_recovery_evidence(root)
    return {
        "root": str(root),
        "recovery_required": bool(recovery),
        "recovery": recovery,
        "mode": mode,
        "reason": reason,
        "project": cfg.get("name") or root.name,
        "project_cn": cfg.get("name_cn"),
        "user": vcs.developer_identity(root),
        "vcs_mode": policy["vcs_mode"],
        "branch_policy": policy["policy"],
        "needs_choice": policy["needs_choice"],
        "visibility": visibility["policy"],
        "visibility_needs_choice": visibility["needs_choice"],
        "version_guess": guess_version(root),
        "agents": {"markers": marker_agents(root), "env": env or None,
                   "resolved_without_prompt": (marker_agents(root) or (parse_agents(env) if env else None))},
        "scaffold": {"bundle_version": L.bundle_version(), "project_version": scaffold_marker.read_version(root),
                     "pending": scaffold_marker.read_pending(root),
                     "rewrite_queue": len(L.queue_entries(root))},
        "memory_files": sorted(L.memory_bodies(root)),
        "code_units": migrate.detect_code_units(root, cfg.get("name") or root.name),
        "docs": migrate.scan_docs(root),
        "skill_packages": migrate.scan_skill_packages(root),
        "path_map": migrate.path_map_preview(root, guess_version(root) or "{version}", cfg.get("name") or root.name),
        "inputs": migrate.scan_inputs(root),
        "is_template_project": L.is_template_project(root),
        "non_empty": migrate.has_code(root),
    }


# ── 备份 ────────────────────────────────────────────────────────────────────
BACKUP_ITEMS = (".aidp", "AGENTS.md", "CLAUDE.md", "README.md", ".gitignore", "docs/init",
                "docs/architecture", "memory/aidp-config.yaml", "memory/README.md",
                ".claude/settings.json", ".codex/hooks.json", ".codex/config.toml", ".dsh/hooks.json")


class Backup:
    """升级备份：`overwrite` / 首次接入时整体快照；其余情况在覆盖某个已有文件前按需逐文件备份。"""

    def __init__(self, root: Path, rep: Report):
        self.root, self.rep, self.dir = root, rep, None

    def _ensure_dir(self):
        if self.dir is None:
            self.dir = self.root / f".aidp-backup-{datetime.now().strftime('%Y%m%d%H%M%S%f')}"
            self.dir.mkdir(parents=True)
        return self.dir

    def full(self, keep_last: int, keep_days: int):
        pr = L.prune_backups(self.root, keep_last, keep_days)
        for name in pr["removed"]:
            self.rep.act("prune", name, "超出备份保留策略")
        root = self.root
        items = [r for r in BACKUP_ITEMS if (root / r).exists()]
        items += [rel_of(root, p) for p in sorted((root / "docs").rglob("README.md"))] if (root / "docs").is_dir() else []
        items += [rel_of(root, p) for p in sorted((root / "memory").glob("*.md"))] if (root / "memory").is_dir() else []
        if not items:
            return None
        dst = self._ensure_dir()
        for rel in items:
            src = root / rel
            if src.is_dir():
                shutil.copytree(src, dst / rel, dirs_exist_ok=True, symlinks=True,
                                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            elif src.is_file():
                (dst / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst / rel)
        self.rep.act("backup", dst.name, f"{len(items)} 项")
        return dst

    def save(self, rel: str):
        """覆盖 `rel` 之前调用：文件存在且本轮尚未备份过 → 复制进备份目录。"""
        src = self.root / rel
        if not src.is_file() or src.is_symlink():
            return
        first = self.dir is None
        dst = self._ensure_dir() / rel
        if dst.exists():
            return
        _mkdir(dst.parent, parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        if first:
            self.rep.act("backup", self.dir.name, "覆盖前逐文件备份")

    def save_tree(self, rel: str):
        """删除目录前备份整棵子树；失败由调用方决定是否保留源目录。"""
        src = self.root / rel
        if not src.is_dir() or src.is_symlink():
            return None
        first = self.dir is None
        dst = self._ensure_dir() / rel
        if not dst.exists():
            _mkdir(dst.parent, parents=True, exist_ok=True)
            shutil.copytree(src, dst, symlinks=True)
        if first:
            self.rep.act("backup", self.dir.name, "删除前目录备份")
        return dst


class LegacyChangedDuringMigration(RuntimeError):
    """Keep post-backup user changes in the legacy tree during rollback."""


MIGRATION_FAILURE_LEDGER = ".aidp-migration-failure.json"
MIGRATION_FAILURE_SCHEMA = "aidp.migration-failure/v1"


def _legacy_backup_files(root: Path, legacy: Path, saved: Path, rep: Report) -> list:
    """Report each backed-up file; classify only against an available old manifest."""
    baseline = installed_manifest(root)
    if not isinstance(baseline, dict) or any(
            not isinstance(key, str) or not isinstance(value, str)
            or not re.fullmatch(r"[0-9a-f]{64}", value)
            for key, value in baseline.items()):
        baseline = None
    entries = []
    for path in sorted(legacy.rglob("*")):
        if path.is_dir() and not path.is_symlink():
            continue
        rel = path.relative_to(legacy).as_posix()
        if baseline is None:
            classification = "unclassified"
        elif rel.split("/", 1)[0] not in L.GATED_DIRS:
            classification = "unclassified"
        elif rel not in baseline:
            classification = "added"
        elif path.is_symlink() or L.sha256(path.read_bytes()) != baseline[rel]:
            classification = "modified"
        else:
            continue
        entry = {"source": rel,
                 "backup": (saved / rel).relative_to(root).as_posix(),
                 "classification": classification}
        entries.append(entry)
        rep.note(f"旧运行目录备份（{classification}）：{rel} → {entry['backup']}")
    return entries


def _complete_tree_state(directory: Path) -> dict:
    """Compare a legacy backup without following links or omitting user files."""
    state = {}
    for path in (directory, *directory.rglob("*")):
        info = path.lstat()
        rel = path.relative_to(directory).as_posix()
        mode = stat.S_IMODE(info.st_mode)
        if stat.S_ISLNK(info.st_mode):
            value = ("link", mode, os.readlink(path))
        elif stat.S_ISDIR(info.st_mode):
            value = ("directory", mode)
        elif stat.S_ISREG(info.st_mode):
            value = ("file", mode, L.sha256(path.read_bytes()))
        else:
            raise RuntimeError(f"旧运行目录包含无法安全备份的文件类型：{path}")
        state[rel] = value
    return state


def _legacy_state_digest(directory: Path) -> str:
    state = _complete_tree_state(directory)
    return L.sha256(json.dumps(state, sort_keys=True, ensure_ascii=False,
                             separators=(",", ":")).encode("utf-8"))


def migration_failure_evidence(root: Path):
    """Accept a failed migration only while its complete backup matches the old tree."""
    path = root / MIGRATION_FAILURE_LEDGER
    if path.is_symlink() or not path.is_file():
        return None
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(record, dict) or record.get("schema") != MIGRATION_FAILURE_SCHEMA \
                or record.get("status") != "failed" or record.get("legacy_path") != ".aidp" \
                or record.get("version") != L.bundle_version() \
                or record.get("project_version") != scaffold_marker.read_version(root) \
                or not isinstance(record.get("failure_stage"), str) \
                or not record["failure_stage"] or not isinstance(record.get("at"), str):
            return None
        backup_rel = record.get("backup_path")
        if not isinstance(backup_rel, str):
            return None
        parts = Path(backup_rel).parts
        if len(parts) != 2 or not re.fullmatch(r"\.aidp-backup-\d{20}", parts[0]) \
                or parts[1] != ".aidp":
            return None
        backup = root.joinpath(*parts)
        legacy = root / ".aidp"
        if backup.parent.is_symlink() or backup.is_symlink() \
                or not backup.is_dir() or legacy.is_symlink() or not legacy.is_dir():
            return None
        digest = _legacy_state_digest(legacy)
        if digest != record.get("legacy_digest") \
                or digest != record.get("backup_digest") \
                or _legacy_state_digest(backup) != digest:
            return None
        return record
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        return None


def _write_migration_failure(root: Path, evidence: dict, stage: str, exc: Exception):
    record = {"schema": MIGRATION_FAILURE_SCHEMA, "status": "failed",
              "legacy_path": ".aidp", "version": L.bundle_version(),
              "project_version": scaffold_marker.read_version(root),
              "backup_path": evidence["backup_path"],
              "legacy_digest": evidence["legacy_digest"],
              "backup_digest": evidence["backup_digest"],
              "failure_stage": stage, "at": datetime.now().astimezone().isoformat(),
              "reason": str(exc)[:300]}
    fd, temporary = tempfile.mkstemp(prefix=".aidp-migration-failure-", suffix=".tmp", dir=root)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as stream:
            json.dump(record, stream, ensure_ascii=False, sort_keys=True)
            stream.write("\n")
        os.replace(temporary, root / MIGRATION_FAILURE_LEDGER)
    finally:
        if os.path.lexists(temporary):
            os.unlink(temporary)


# ── 契约 ────────────────────────────────────────────────────────────────────
def gate_decision(proj_raw, scaffold_raw, pending, queue_nonempty, force) -> str:
    pv, sv = L.parse_ver(proj_raw), L.parse_ver(scaffold_raw)
    if force or pv is None or sv is None or pv < sv:
        return "overwrite"
    if pv == sv:
        return "overwrite" if (pending or queue_nonempty) else "fill"
    return "protect"


def snapshot_optional_rules(root: Path, homes) -> dict:
    """装运行包**之前**先留一份：可选规则的「上一版模板」与「已安装副本」字节。

    ⛔ 必须在安装前取：`templates/` 是受管契约，安装后模板位已是**新版**，
    再比就分不出「用户改过」和「版本升级」了。
    """
    snapshot = {}
    for home in homes:
        for tpl_rel, inst_rel in L.OPTIONAL_RULES:
            tpl, inst = root / home / tpl_rel, root / home / inst_rel
            if not inst.is_file():
                continue
            snapshot[(home, tpl_rel, inst_rel)] = (
                tpl.read_bytes() if tpl.is_file() else None, inst.read_bytes())
    return snapshot


def refresh_optional_rules(root: Path, homes, snapshot: dict, rep: Report):
    """已安装的可选规则随模板位刷新；安装副本被本地改过则保留并告警。

    ★ 这条通道是**必须的**：可选规则的安装位（`<运行根>/rules/webmcp.md`）不在下发面里 ——
    契约真源里没有它，运行包把它当用户文件原样带过去，两条同步路径都碰不到。
    不专门刷新，它就永久停在安装那天的版本（`rules/README.md` 与 `templates/README.md`
    都对外承诺了「随升级自动刷新」）。
    """
    active = {(tpl_rel, inst_rel) for tpl_rel, inst_rel in L.OPTIONAL_RULES}
    for home in homes:
        runtime = root / home
        manifest_path = runtime / runtime_layout.RUNTIME_MANIFEST
        manifest = runtime_layout._read_manifest(runtime) if manifest_path.is_file() else None
        # ★ 退役清理：上一版装过、本轮 OPTIONAL_RULES 已不含的安装位 —— 上游淘汰某可选规则后，
        #   它在下发面里没有对应模板、运行包又把它当用户文件带走，不专门处理就永久停在无来源旧版、
        #   且无任何告警通道。判据与 refresh 同构：安装副本 == 上一版模板（未被本地改过）才删；
        #   被改过则保留并告警（本地改动无法回流，须人工确认）。
        for (h, tpl_rel, inst_rel), (old_tpl, old_inst) in snapshot.items():
            if h != home or (tpl_rel, inst_rel) in active:
                continue
            inst = runtime / inst_rel
            if not inst.is_file():
                continue
            unmodified = old_tpl is not None and old_inst is not None and old_inst == old_tpl
            if not unmodified or inst.read_bytes() != old_inst:
                rep.warn(f"{home}/{inst_rel} 属已退役的可选规则（模板位已移除），"
                         f"但安装副本被本地改过、未删除；确认无用后手动删除")
                continue
            runtime_layout._assert_contained(inst, runtime)
            inst.unlink()
            registered = manifest is not None and inst_rel in manifest["files"]
            if registered:
                manifest["files"].pop(inst_rel, None)
                write_if_diff(manifest_path, (json.dumps(manifest, ensure_ascii=False,
                                                       indent=2, sort_keys=True) + "\n").encode("utf-8"))
            rep.act("remove", f"{home}/{inst_rel}", "已退役的可选规则，安装副本随升级清理")
        for tpl_rel, inst_rel in L.OPTIONAL_RULES:
            new_tpl, inst = runtime / tpl_rel, runtime / inst_rel
            if not new_tpl.is_file() or not inst.is_file():
                continue
            old_tpl, old_inst = snapshot.get((home, tpl_rel, inst_rel), (None, None))
            new = new_tpl.read_bytes()
            if inst.read_bytes() == new:
                continue
            # 「本地改过」的判据 = 安装副本 ≠ **上一版**模板；取不到上一版时保守判为改过。
            modified = (old_tpl is None or old_inst is None or old_inst != old_tpl
                        or inst.read_bytes() != old_inst)
            if modified:
                rep.warn(f"{home}/{inst_rel} 与上一版模板位不一致（疑似本地修改），未覆盖；"
                         f"确认后跑 `python3 {home}/scripts/check_webmcp.py --install-rule --force` 重装")
                continue
            runtime_layout._assert_contained(inst, runtime)
            registered = manifest is not None and inst_rel in manifest["files"]
            if registered and (inst_rel not in runtime_layout._manifest_user_files(manifest)
                               or runtime_layout._file_metadata(inst) != manifest["files"][inst_rel]):
                rep.warn(f"{home}/{inst_rel} 与运行清单不一致，未覆盖；请人工核对该规则及 manifest")
                continue
            write_if_diff(inst, new)
            if registered:
                # 只更新本次已证明未被用户改动的规则，保留其他全部指纹与 user_files 归属。
                manifest["files"][inst_rel] = runtime_layout._file_metadata(inst)
                write_if_diff(manifest_path, (json.dumps(manifest, ensure_ascii=False,
                                                       indent=2, sort_keys=True) + "\n").encode("utf-8"))
            rep.act("update", f"{home}/{inst_rel}", "已安装的可选规则随模板升级")


def installed_manifest(root: Path):
    """项目里上一版脚手架安装的契约指纹（`<运行根>/skills/aidp-code-engineer/assets/CONTRACT_MANIFEST.json`）。

    运行中的脚手架就是项目内安装位时，它已是新版指纹，无法区分「本地改动」与「版本差异」→ 返回 None。
    """
    target = L.installed_skill_dir(root, L.MANIFEST_REL)
    if target is None or target.resolve() == L.SKILL_DIR.resolve():
        return None
    try:
        return json.loads((target / L.MANIFEST_REL).read_text(encoding="utf-8")).get("files") or {}
    except (OSError, ValueError):
        return None


LEGACY_ROUTER_REL = ".aidp/skills/aidp-cmd"
LEGACY_ROUTER_MARK = "<!-- 命令表由 .aidp/scripts/agent_sync.py 按 .aidp/commands/ 维护；改命令请改 .aidp/commands/ 后重跑该脚本 -->"
LEGACY_ROUTER_OPENAI_YAML = "policy:\n  allow_implicit_invocation: false\n"


def _legacy_frontmatter(text: str) -> dict:
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n", text, re.S)
    out = {}
    if not m:
        return out
    for line in m.group(1).splitlines():
        kv = re.match(r"^([A-Za-z_-]+)\s*:\s*(.*)$", line)
        if kv:
            out[kv.group(1)] = kv.group(2).strip().strip('"').strip("'")
    return out


def _legacy_title_description(text: str) -> str:
    m = re.search(r"^#\s+/?[\w-]+\s*[—-]+\s*(.+?)\s*$", text, re.M)
    if not m:
        return ""
    desc = re.sub(r"[（(]\s*★\s*[)）]|★", "", m.group(1)).strip()
    return f"AIDP 命令：{desc}"


def _legacy_router_skill(root: Path) -> str:
    commands = []
    source = root / ".aidp/commands"
    if source.is_dir():
        for command in sorted(source.glob("*.md")):
            if command.stem.upper() == "README":
                continue
            text = L.read_text(command)
            fm = _legacy_frontmatter(text)
            desc = fm.get("description") or _legacy_title_description(text) or f"AIDP 命令 /{command.stem}"
            commands.append((command.stem, desc.replace('"', "'"), fm.get("argument-hint", "")))
    with_hint = any(hint for _name, _desc, hint in commands)
    if with_hint:
        head = "| 命令 | 用途 | 参数格式 |\n|------|------|---------|\n"
        rows = "\n".join(f"| `{name}` | {desc} | {hint or '见命令文件「参数」段'} |"
                         for name, desc, hint in commands)
    else:
        head = "| 命令 | 用途 |\n|------|------|\n"
        rows = "\n".join(f"| `{name}` | {desc} |" for name, desc, _hint in commands)
    names = " / ".join(name for name, _desc, _hint in commands)
    return (
        "---\n"
        "name: aidp-cmd\n"
        f'description: "AIDP 命令统一入口：aidp-cmd <命令> [参数]。可用命令：{names}"\n'
        "disable-model-invocation: true\n"
        "user-invocable: true\n"
        "---\n"
        f"{LEGACY_ROUTER_MARK}\n\n"
        "# aidp-cmd — AIDP 命令入口\n\n"
        "本 SKILL 是本项目全部 AIDP 命令的统一入口，**仅由用户显式调用**。\n\n"
        "## 调用方式\n\n"
        "    aidp-cmd <命令> [参数…]\n\n"
        "## 参数解析规则（确定性，⛔ 不做任何推断）\n\n"
        "1. 调用文字去掉开头的 `aidp-cmd`（连同 `$` / `/` 前缀）后，**第一个词 = 命令名**。\n"
        "2. 命令名之后的**全部文字原样**作为该命令的参数 `$ARGUMENTS`：不增删、不改写、不调整顺序与引号；"
        "没有其余文字时 `$ARGUMENTS` 为空串。\n"
        "3. 命令文件里出现的 `$ARGUMENTS`、`${ARGUMENTS}`、`${ARGUMENTS:-}` 一律**按文本替换**为第 2 步得到的参数原文；"
        "⛔ 不从环境变量、上下文或历史对话里另找参数。\n\n"
        "示例：`aidp-cmd sprint-autopilot --unattended --no-loop` → 命令名 `sprint-autopilot`，"
        "`$ARGUMENTS` = `--unattended --no-loop`。\n\n"
        "## 执行步骤\n\n"
        "1. 按上面的规则取命令名与 `$ARGUMENTS`。\n"
        "2. 命令名不在下表中，或调用时没给命令名 → 把下表列给用户、请其选择，⛔ 不要猜。\n"
        "3. 完整读取 `.aidp/commands/<命令名>.md`，代入 `$ARGUMENTS` 后按其内容逐步执行（该文件是命令的唯一权威，"
        "参数格式见其开头的「参数」段）。\n"
        "4. 文中出现的 Claude Code 专有工具名，按 `.aidp/reference/agent-tools.md` 换成当前 Agent 的等价能力。\n\n"
        "## 可用命令\n\n"
        f"{head}{rows}\n"
    )


def _legacy_router_is_generated(root: Path, router: Path) -> bool:
    expected = {"SKILL.md", "agents", "agents/openai.yaml"}
    try:
        entries = {p.relative_to(router).as_posix() for p in router.rglob("*")}
    except OSError:
        return False
    if entries != expected:
        return False
    agents = router / "agents"
    skill = router / "SKILL.md"
    policy = agents / "openai.yaml"
    if (router.is_symlink() or agents.is_symlink() or skill.is_symlink() or policy.is_symlink()
            or not agents.is_dir() or not skill.is_file() or not policy.is_file()):
        return False
    return (L.read_text(skill) == _legacy_router_skill(root)
            and L.read_text(policy) == LEGACY_ROUTER_OPENAI_YAML)


def cleanup_obsolete_router(root: Path, mode: str, bk: "Backup", rep: Report):
    if mode not in ("migrate", "upgrade"):
        return
    router = root / LEGACY_ROUTER_REL
    if not router.is_dir() or router.is_symlink():
        return
    if not _legacy_router_is_generated(root, router):
        try:
            saved = bk.save_tree(LEGACY_ROUTER_REL)
        except OSError as exc:
            rep.warn(f"旧命令路由备份失败，已保留原目录：{exc}")
            return
        if saved is None:
            rep.warn("旧命令路由无法备份，已保留原目录")
            return
        rep.warn(f"旧命令路由已备份：{saved.relative_to(root).as_posix()}")
    shutil.rmtree(router)
    rep.act("remove", LEGACY_ROUTER_REL + "/", "原生命令适配不再使用统一路由")



# ── docs / memory / 根文件 ─────────────────────────────────────────────────
def _prev_delivered(root: Path, bundle_rel: str):
    """上一版脚手架安装进项目的同名下发件字节（运行中的脚手架即安装位时无从比较 → None）。"""
    target = L.installed_skill_dir(root, bundle_rel)
    if target is None or target.resolve() == L.SKILL_DIR.resolve():
        return None
    p = target / bundle_rel
    return p.read_bytes() if p.is_file() else None


def render_home_bytes(data: bytes, home: str) -> bytes:
    """把下发文本里的 `{{AIDP_HOME}}` 渲染成本次装配的运行根。

    ⛔ 下发文档**不能**写死 `.aidp/`：那是模板仓库的维护源，下游项目根**没有**这个目录，
    于是 `docs/**/README.md`、`memory/README.md`、`memory/aidp-config.yaml` 里那批
    「见 `.aidp/agents/version-auditor.md`」「跑 `python3 .aidp/scripts/commit_gate.py`」
    在下游**全是死链 / 跑不起来的命令**。此前只有 `docs/init/*.md` 走渲染，其余三类漏了。
    """
    try:
        return data.decode("utf-8").replace("{{AIDP_HOME}}", home).encode("utf-8")
    except UnicodeDecodeError:
        return data


def sync_delivered_file(root: Path, rel: str, sp: Path, bundle_rel: str, bk: "Backup", rep: Report,
                        home: str = None):
    """项目会改写的下发文件（docs 结构性 README、memory/README.md）：未改过才刷新，改过的进语义改写队列。"""
    dp, data = root / rel, sp.read_bytes()
    prev = _prev_delivered(root, bundle_rel)
    if home:
        # ⛔ 两侧必须同口径渲染：只渲染新件、不渲染上一版下发件，会让「项目没改过」被误判成「改过了」，
        #    刷新退化成入队，用户每次升级都收到一堆本该自动完成的语义改写待办。
        data = render_home_bytes(data, home)
        if prev is not None:
            prev = render_home_bytes(prev, home)
    verdict = L.decide_user_fillable(root, rel, dp.read_bytes(), data, prev)
    if verdict == "uptodate":
        if dp.read_bytes() == data:
            L.uf_record(root, rel, data)
    elif verdict == "refresh":
        bk.save(rel)
        write_if_diff(dp, data)
        L.uf_record(root, rel, data)
        rep.act("update", rel)
    elif L.enqueue(root, rel, sp):
        rep.act("queue", rel, "项目改过的下发文件，待语义合并新版")


def _retire_docs_init(root: Path, rep: Report, bk: "Backup"):
    """删除下游 `docs/init/` 里 bundle 已不再提供的 `.md`（范式文档改名/合并/删除后收旧）。

    ⛔ 只删 `docs/init/`——那是范式文档、纯模板产物，不像 `architecture/` 骨架那样由项目填写；
    删除前先备份（`bk.save`），用户仍可从 `.aidp-backup-*` 取回。其余 `docs/**`（含 `README.md`、
    `deployment/`）含有项目维护内容，不在本清理范围。
    """
    want = {rel for rel, _sp in L.iter_files(L.ASSETS / "docs") if rel.startswith("init/")}
    init = root / "docs" / "init"
    if not init.is_dir():
        return
    for path in sorted(init.rglob("*.md")):
        rel = "init/" + path.relative_to(init).as_posix()
        if rel in want:
            continue
        bk.save(f"docs/{rel}")
        path.unlink()
        rep.act("remove", f"docs/{rel}", "范式文档新版已不提供")


def sync_docs(root: Path, was_aidp: bool, rep: Report, bk: "Backup", agents: list):
    base = L.ASSETS / "docs"
    home = runtime_home_for(agents)
    if was_aidp:
        _retire_docs_init(root, rep, bk)
    for rel, sp in L.iter_files(base):
        # 跨版本工具由项目实际使用时建立；模板索引不制造空目录，
        # 已有索引属于用户内容。必要导航交 ensure_nav_readmes/readme_policy。
        if rel.startswith("deployment/tools/") and Path(rel).name == "README.md":
            continue
        dp = root / "docs" / rel
        data = sp.read_bytes()
        if rel.endswith(".md"):
            # ⛔ 不能只渲染 `init/`：`docs/**/README.md` 同样逐字下发给下游，
            #    写死的运行契约路径在那边一律断链（见 render_home_bytes）。
            data = render_home_bytes(data, home)
        if rel.startswith("architecture/") and rel.count("/") == 1 and not rel.endswith("README.md"):
            # 约束骨架由项目填写：缺失才建；已有的按指纹台账判——没填过就刷新，填过且骨架变了入语义改写队列
            if not dp.exists():
                write_if_diff(dp, data)
                L.uf_record(root, f"docs/{rel}", data)
                rep.act("create", f"docs/{rel}")
            elif was_aidp:
                sync_delivered_file(root, f"docs/{rel}", sp, f"assets/docs/{rel}", bk, rep, home=home)
            continue
        if not dp.exists():
            write_if_diff(dp, data)
            if not rel.startswith("init/"):
                L.uf_record(root, f"docs/{rel}", data)
            rep.act("create", f"docs/{rel}")
        elif rel.startswith("init/"):
            if dp.read_bytes() != data:
                bk.save(f"docs/{rel}")
                write_if_diff(dp, data)
                rep.act("update", f"docs/{rel}")
        elif was_aidp:
            sync_delivered_file(root, f"docs/{rel}", sp, f"assets/docs/{rel}", bk, rep,
                                home=home if rel.endswith(".md") else None)
        elif dp.read_bytes() != data:
            rep.note(f"docs/{rel} 已存在且非 AIDP 版本，保留原文；AIDP 版见 {rel_of(L.SKILL_DIR.parent, sp)}")


def _yaml_top_blocks(text: str) -> dict:
    blocks, cur, buf = {}, None, []
    pending_comments = []
    for ln in text.splitlines():
        m = re.match(r"^([A-Za-z_][\w-]*):", ln)
        if m:
            if cur:
                blocks[cur] = "\n".join(buf).rstrip() + "\n"
            cur, buf = m.group(1), pending_comments + [ln]
            pending_comments = []
        elif cur and (ln.startswith((" ", "\t")) or not ln.strip()):
            buf.append(ln)
        elif ln.startswith("#"):
            if cur and buf and not buf[-1].strip():
                blocks[cur] = "\n".join(buf).rstrip() + "\n"
                cur, buf = None, []
            if cur:
                buf.append(ln)
            else:
                pending_comments.append(ln)
    if cur:
        blocks[cur] = "\n".join(buf).rstrip() + "\n"
    return blocks


_TOP_KEY_RE = re.compile(r"^([A-Za-z_][\w-]*):")
_SUB_KEY_RE = re.compile(r"^  ([A-Za-z_][\w-]*):")


def _yaml_sub_entries(block: str) -> "dict[str, list[str]]":
    """顶层段内**恰好两格缩进**的直接子键 → 该子键的完整行片段（含其前置注释）。

    只认两格缩进；更深的缩进、列表项、续行都并进它所属的子键。
    """
    entries: "dict[str, list[str]]" = {}
    cur, buf, pending = None, [], []
    for line in block.splitlines()[1:]:          # 跳过顶层 `key:` 那一行
        matched = _SUB_KEY_RE.match(line)
        if matched:
            if cur is not None:
                entries[cur] = buf
            cur, buf, pending = matched.group(1), pending + [line], []
        elif cur is None:
            if line.strip().startswith("#"):
                pending.append(line)
        elif line.strip().startswith("#") or not line.strip():
            pending.append(line)               # 归属未定：可能是下一个子键的前置注释
        else:
            buf.extend(pending)
            pending = []
            buf.append(line)
    if cur is not None:
        entries[cur] = buf
    return entries


def _fill_missing_sub_keys(have: str, tpl: str, skipped=None) -> "tuple[str, list[str]]":
    """把模板里新增的**二级配置键**补进项目已有的同名顶层段，已有键一字不动。

    ⛔ 只补不改：新版本在 `notify:` / `cicd:` / `commit_gate:` 这类**已存在**的段里加子键时，
    原先只比顶层 key 的做法会让下游永远收不到——新功能读到 `None` 静默失效，且无任何告警。
    风格不一致（项目段里一个两格子键都认不出、却又非空）时**整段跳过**，⛔ 宁可不补也不
    往里塞一份缩进对不上的 YAML。
    """
    tpl_blocks = _yaml_top_blocks(tpl)
    lines = have.splitlines(keepends=True)
    newline = "\r\n" if "\r\n" in have else "\n"
    # 顶层段的起止行号（右开区间），尾部空行不算在段内。
    bounds, current, start = {}, None, 0
    for index, line in enumerate(lines):
        matched = _TOP_KEY_RE.match(line)
        if matched:
            if current is not None:
                bounds[current] = (start, index)
            current, start = matched.group(1), index
    if current is not None:
        bounds[current] = (start, len(lines))

    additions, filled = {}, []
    for key, (begin, end) in bounds.items():
        tpl_block = tpl_blocks.get(key)
        if tpl_block is None:
            continue
        tpl_entries = _yaml_sub_entries(tpl_block)
        if not tpl_entries:
            continue
        value = lines[begin].split(":", 1)[1].strip()
        if value and not value.startswith("#"):
            # 内联映射、scalar、list、块标量、anchor 等均不能直接追加块式子键。
            # 不用宽松 YAML 解析器猜测或重排用户内容，原样保留并报告未自动补齐。
            if skipped is not None:
                skipped.append(key)
            continue
        block_lines = lines[begin:end]
        have_names = {m.group(1) for m in
                      (_SUB_KEY_RE.match(line) for line in block_lines[1:]) if m}
        body = [line for line in block_lines[1:] if line.strip()]
        if body and not have_names:
            if skipped is not None:
                skipped.append(key)
            continue                            # 缩进风格对不上，不碰
        missing = [name for name in tpl_entries if name not in have_names]
        if not missing:
            continue
        chunk = []
        for name in missing:
            chunk.extend(tpl_entries[name])
            filled.append(f"{key}.{name}")
        tail = end
        while tail > begin and not lines[tail - 1].strip():
            tail -= 1
        additions[tail] = chunk

    if not additions:
        return have, []
    out = []
    for index, line in enumerate(lines):
        if index in additions:
            if out and not out[-1].endswith(("\n", "\r")):
                out[-1] += newline
            out.extend(item + newline for item in additions.pop(index))
        out.append(line)
    for chunk in additions.values():            # 插入点落在文件末尾
        if out and not out[-1].endswith(("\n", "\r")):
            out[-1] += newline
        out.extend(item + newline for item in chunk)
    return "".join(out), filled


def snapshot_config_template(root: Path):
    """只信任安装位的旧交付件；在运行包备份/替换及 self-install 前调用。"""
    target = L.installed_skill_dir(root, L.CONFIG_TPL_REL)
    if target is None:
        return None
    try:
        runtime_layout._assert_contained(target / L.CONFIG_TPL_REL, root)
        marker = runtime_layout._assert_contained(target / ".aidp-scaffold-generated", root)
        if not marker.is_file() or marker.read_bytes() != b"aidp-code-engineer\n":
            return None
        return _prev_delivered(root, L.CONFIG_TPL_REL)
    except (OSError, ValueError):
        return None


def _config_nodes(text: str, strict=True):
    """定位块式 YAML 的键片段，不反序列化或重排用户文件；歧义时拒绝清理。"""
    lines = text.splitlines(keepends=True)
    nodes, stack = {}, []
    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        while stack and indent <= nodes[stack[-1]]["indent"]:
            nodes[stack.pop()]["end"] = index
        # 标量/列表/用户专属段的内部不再解释成配置键。
        if stack and not nodes[stack[-1]]["mapping"]:
            continue
        match = re.fullmatch(r"( *)([A-Za-z_][\w-]*):(?:\s+(.*))?", line.rstrip("\r\n"))
        if match is None or (indent and not stack):
            if strict:
                return None
            continue  # 宽松模式只提取人工核对路径，绝不作为删除依据。
        value = match.group(3) or ""
        # anchor/alias/merge 可让删除一处改变其他键含义，必须保留待人工判断。
        if strict and re.search(r"(?:^|[\s,\[{])[&*][\w-]+", value.split(" #", 1)[0]):
            return None
        path = (*stack[-1], match.group(2)) if stack else (match.group(2),)
        if strict and path in nodes:
            return None
        nodes[path] = {"start": index, "end": len(lines), "indent": indent,
                       "multiline": value.startswith(("|", ">")),
                       "mapping": (not value or value.startswith("#")
                                   or (not strict and value.startswith("&"))) and path != ("custom_user",)}
        stack.append(path)
    return nodes


def _config_review_paths(previous: str, incoming: str):
    """仅供告警的候选完整路径；无可信基线时不声称这些键属于模板。"""
    old, new = (_config_nodes(text, strict=False) for text in (previous, incoming))
    return [".".join(path) for path in old if path[0] != "custom_user" and path not in new
            and not any(child[:-1] == path for child in old)]


def _retire_config_keys(have: str, previous: str, incoming: str):
    """旧模板曾提供、新模板已删除的叶子键：原样删除，用户改动留存。"""
    old, new, current = (_config_nodes(text) for text in (previous, incoming, have))
    if old is None or new is None or current is None:
        paths = _config_review_paths(previous, incoming)
        return have, [], ["配置含不能安全定位的 YAML 结构，退休键未自动清理；待核对键："
                          + "、".join(paths or ["无法提取完整键路径，请人工核对旧模板"])]
    old_lines, lines = previous.splitlines(keepends=True), have.splitlines(keepends=True)
    removed, review, cut = [], [], set()

    def content(source, node):
        return [line.rstrip("\r\n") for line in source[node["start"]:node["end"]]
                if node["multiline"] or (line.strip() and not line.lstrip().startswith("#"))]

    for path, node in old.items():
        if path[0] == "custom_user" or path in new:
            continue
        if node["mapping"] and any(key[:-1] == path for key in old):
            continue  # 按叶子清理，退休段里的用户新增键仍需保留。
        parents = [path[:i] for i in range(1, len(path))]
        opaque = next((p for p in parents if (p in new and not new[p]["mapping"])
                       or (p in current and not current[p]["mapping"])), None)
        label = ".".join(path)
        if opaque is not None:
            review.append(label + "（父段不是块式映射，无法判定）")
            continue
        local = current.get(path)
        if local is None:
            continue
        if content(lines, local) != content(old_lines, node):
            review.append(label + "（项目已修改）")
            continue
        cut.update(i for i in range(local["start"], local["end"])
                   if lines[i].strip() and not lines[i].lstrip().startswith("#"))
        removed.append(label)
    # 已退休的映射段仅在清空后删除键行；注释和未知用户子键原样留存。
    for path, node in reversed(list(current.items())):
        if path not in old or path in new or path[0] == "custom_user" or not node["mapping"]:
            continue
        body = [i for i in range(node["start"] + 1, node["end"])
                if lines[i].strip() and not lines[i].lstrip().startswith("#")]
        if body and all(i in cut for i in body):
            # 用户在段标题上添加的说明也不随模板删除。
            if lines[node["start"]].rstrip("\r\n") == old_lines[old[path]["start"]].rstrip("\r\n"):
                cut.add(node["start"])
    return "".join(line for i, line in enumerate(lines) if i not in cut), removed, review


_HOME_FORMS = (".claude/aidp", ".agents/aidp", ".aidp", ".claude", ".agents")


def _norm_home(line: str) -> str:
    """把各种运行根写法归一成 `<HOME>`，用于和静态退休表里的随附注释比较。"""
    for home in _HOME_FORMS:
        line = line.replace(home + "/", "<HOME>/")
    return line.strip()


def _retire_static_config_keys(have: str):
    """按静态退休表清理「用户没改过」的退休键，不依赖任何旧模板快照。

    只删值仍等于退役前随附值的键，连同紧贴其上、与随附文字逐行一致的注释块；键删空后其段标题一并删除。
    值被改过的键、被改过的注释、用户在该段新增的内容一律原样保留。
    返回 (新文本, 已清理路径, 因项目修改而保留的路径, 需人工核对的提示)。
    """
    entries = [e for e in aidp_config.RETIRED_CONFIG_KEYS]
    nodes = _config_nodes(have)
    if nodes is None:
        loose = _config_nodes(have, strict=False) or {}
        stuck = [".".join(e["path"]) for e in entries if e["path"] in loose]
        return have, [], [], (["配置含不能安全定位的 YAML 结构，退休键未自动清理；待核对键：" + "、".join(stuck)]
                              if stuck else [])
    lines = have.splitlines(keepends=True)
    cut, removed, kept = set(), [], []
    for entry in entries:
        path = entry["path"]
        node = nodes.get(path)
        if node is None:
            continue
        label = ".".join(path)
        raw = lines[node["start"]].rstrip("\r\n")
        # 静态表记录完整随附标量；不能剥掉用户行内注释后把整行误判为默认值。
        value = raw.split(":", 1)[1].strip()
        tail = [x for x in lines[node["start"] + 1:node["end"]]
                if x.strip() and not x.lstrip().startswith("#")]
        if node["mapping"] or node["multiline"] or tail or value not in entry["shipped"]:
            kept.append(label)
            continue
        cut.add(node["start"])
        shipped = [c for c in entry["comments"]]
        above = node["start"] - len(shipped)
        if shipped and above >= 0 and [_norm_home(x) for x in lines[above:node["start"]]] == shipped:
            cut.update(range(above, node["start"]))
        removed.append(label)
        parent = nodes.get(path[:-1]) if len(path) > 1 else None
        if parent is not None and parent["mapping"] and lines[parent["start"]].rstrip("\r\n") == path[0] + ":":
            rest = [i for i in range(parent["start"] + 1, parent["end"])
                    if i not in cut and lines[i].strip()
                    and (not lines[i].lstrip().startswith("#")
                         or len(lines[i]) - len(lines[i].lstrip(" ")) > parent["indent"])]
            if not rest:
                cut.add(parent["start"])
                cut.update(i for i in range(parent["start"] + 1, parent["end"]) if not lines[i].strip())
    if not cut:
        return have, removed, kept, []
    out = [line for i, line in enumerate(lines) if i not in cut]
    return "".join(out), removed, kept, []


def report_config_state(root: Path, have: str, rep: Report, project_version=None):
    """只读核对语义变化、未知键与护栏关闭开关；复用运行解析器，兼容内联映射。

    语义变化提示只对「项目升级前的脚手架版本低于该项起始版本」出示（原版本未知时保守出示），
    已在新版本上的项目每次 --force 升级不再重复告警。
    """
    data = aidp_config._parse(have)
    if not isinstance(data, dict):
        rep.warn("配置无法解析，未能核对配置键及护栏开关；请检查 memory/aidp-config.yaml，原文已保留")
        data = {}
    for warning in aidp_config.unknown_key_warnings(data):
        rep.warn("配置核对：" + warning)
    for path, since, note in L.CONFIG_KEY_REINTERPRETED:
        value = aidp_config._dig(data, ".".join(path))
        if value is not None and value != "" and L.config_note_applies(project_version, since):
            rep.warn(f"配置键 {'.'.join(path)} 的含义自 {since} 起变化（值已保留）：{note}")
    off = []
    for path in L.GUARD_OFF_CONFIG_KEYS:
        if aidp_config._bool_value(aidp_config._dig(data, ".".join(path))) is False:
            off.append(".".join(path) + ": false")
    off += [rel for rel in L.GUARD_OFF_FILES if (root / rel).exists()]
    if off:
        rep.warn("护栏处于人工关闭状态（升级不会自动恢复，也不会删除这些开关）：" + "、".join(off)
                 + "。确认故障已排除后请手动恢复；旧 memory/.pretool-guard-off 现仅关闭入口门，迁移请改用 .entry-guard-off")


def sync_config(root: Path, ctx: dict, rep: Report, bk: "Backup", agents=("claude",),
                branch_policy=None, previous_template=None, project_version=None, visibility=None):
    aidp_config.validate_branch_policy(branch_policy)
    aidp_config.validate_visibility(visibility)
    tpl = L.render((L.SKILL_DIR / L.CONFIG_TPL_REL).read_text(encoding="utf-8"), ctx)
    tpl = tpl.replace("{{AIDP_HOME}}", runtime_home_for(agents))
    dst = root / "memory/aidp-config.yaml"
    existed = dst.exists()
    if not existed:
        _mkdir(dst.parent, parents=True, exist_ok=True)
        L.write_text_lf(dst, tpl)
        rep.act("create", "memory/aidp-config.yaml")
    else:
        have = dst.read_bytes().decode("utf-8")
        # 静态退休表：不依赖旧模板快照，从安装位就地升级（旧基线已被新包覆盖）时同样生效。
        have, removed, static_kept, static_review = _retire_static_config_keys(have)
        # 被项目改过而保留的退休键由 report_config_state 经 unknown_key_warnings 如实说明（已退休、值被忽略）。
        for message in static_review:
            rep.warn(message)
        handled = set(removed) | set(static_kept)
        if static_review:
            handled |= {".".join(e["path"]) for e in aidp_config.RETIRED_CONFIG_KEYS}

        def unhandled(paths):
            return [x for x in paths if x.split("（", 1)[0] not in handled]

        if previous_template is None:
            candidates = unhandled(_config_review_paths(have, tpl))
            if candidates:
                rep.warn("缺少可信旧配置模板，未自动清理退休键；已保留现有配置，"
                         "请对照旧交付件与新版模板人工核对，未知用户键不作退休判定；"
                         "新版模板之外的待核对键：" + "、".join(candidates))
        else:
            try:
                previous = L.render(previous_template.decode("utf-8"), ctx)
                previous = previous.replace("{{AIDP_HOME}}", runtime_home_for(agents))
            except UnicodeDecodeError:
                candidates = unhandled(_config_review_paths(have, tpl))
                rep.warn("旧配置模板无法解码，退休键未自动清理；现有配置已保留；"
                         "新版模板之外的待核对键：" + "、".join(candidates or ["无可定位的额外键"]))
            else:
                have, more_removed, review = _retire_config_keys(have, previous, tpl)
                removed = removed + more_removed
                review = unhandled(review)
                if review:
                    rep.warn("退休配置已保留，需人工裁决：" + "、".join(review))
        present = set(re.findall(r"^([A-Za-z_][\w-]*):", have, re.M))
        missing = [(k, v) for k, v in _yaml_top_blocks(tpl).items() if k not in present]
        if missing:
            newline = "\r\n" if "\r\n" in have else "\n"
            separator = newline if have.endswith(("\n", "\r")) else newline * 2
            have += separator + ("\n".join(v for _, v in missing)).replace("\n", newline)
        skipped = []
        have, filled = _fill_missing_sub_keys(have, tpl, skipped)
        if skipped:
            rep.warn("配置段已保留原值，未自动补齐子键（非块式映射或缩进不兼容），"
                     "请对照新版模板检查：" + "、".join(skipped))
        if missing or filled or removed:
            bk.save("memory/aidp-config.yaml")
            write_if_diff(dst, have.encode("utf-8"))
            detail = []
            if missing:
                detail.append("补齐配置段：" + "、".join(k for k, _ in missing))
            if filled:
                detail.append("补齐配置键：" + "、".join(filled))
            if removed:
                detail.append("清理未修改的退休配置键：" + "、".join(removed))
            rep.act("update", "memory/aidp-config.yaml", "；".join(detail))
        report_config_state(root, have, rep, project_version)
    save_branch_policy(root, branch_policy, rep, bk, backup=existed)
    save_visibility(root, visibility, rep, bk, backup=existed)


def save_visibility(root: Path, value, rep: Report, bk: "Backup", backup=True):
    """项目性质：缺参保留原值（沿用现值，不重复询问）；显式选择才写入 `project.visibility`。"""
    aidp_config.validate_visibility(value)
    if value is not None and aidp_config.project_visibility(root)["policy"] != value:
        if backup:
            bk.save("memory/aidp-config.yaml")
        with L.file_mutation(root / "memory/aidp-config.yaml"):
            aidp_config.set_scalar(root, "project.visibility", value)
        rep.act("update", "memory/aidp-config.yaml", "保存项目性质（project.visibility）：" + value)


def save_branch_policy(root: Path, policy, rep: Report, bk: "Backup", backup=True):
    """缺参保留原值；显式偏好沿用配置写入与安装事务，不执行 Git 动作。"""
    aidp_config.validate_branch_policy(policy)
    if policy is not None and aidp_config.read_branch_policy(root) != policy:
        if backup:
            bk.save("memory/aidp-config.yaml")
        with L.file_mutation(root / "memory/aidp-config.yaml"):
            aidp_config.set_scalar(root, "development.branch_policy", policy)
        rep.act("update", "memory/aidp-config.yaml", "保存显式开发分支偏好：" + policy)


def sync_memory(root: Path, ctx: dict, was_aidp: bool, rep: Report, bk: "Backup",
                agents=("claude",)):
    src = L.ASSETS / "memory"
    for tpl, rel in L.MEMORY_TEMPLATES:
        dst = root / rel
        template = (src / tpl).read_bytes()
        fresh = L.render(template.decode("utf-8"), ctx)
        template_label = f"template:{rel}"
        baseline = L._uf_load(root)
        previous_template = baseline.get(template_label)
        if previous_template is None:
            delivered = _prev_delivered(root, f"assets/memory/{tpl}")
            previous_template = L.sha256(delivered) if delivered is not None else None
        template_changed = previous_template != L.sha256(template)
        if not dst.exists():
            _mkdir(dst.parent, parents=True, exist_ok=True)
            L.write_text_lf(dst, fresh)
            L.uf_record(root, rel, dst.read_bytes())
            L.uf_record(root, template_label, template)
            rep.act("create", rel)
            continue
        cur_blob = dst.read_bytes()
        # ★ 骨架改版要能到下游：台账指纹 == 现文件 ⇒ 装上后从没填过 ⇒ 直接换成新骨架。
        #   ⛔ 不能套 `decide_user_fillable` 的「骨架变了」判据：骨架含 `{{date}}`，按渲染结果比每次升级都「变了」。
        if was_aidp and baseline.get(rel) == L.sha256(cur_blob):
            if template_changed and cur_blob != fresh.encode("utf-8"):
                bk.save(rel)
                L.write_text_lf(dst, fresh)
                rep.act("update", rel, "未填写的骨架刷新为新版")
            L.uf_record(root, rel, dst.read_bytes())
            L.uf_record(root, template_label, template)
            continue
        cur = L.read_text(dst)
        rendered = L.render(cur, ctx)          # 只替换残留的占位符本身，已填写的段落原样保留
        if rendered != cur:
            bk.save(rel)
            L.write_text_lf(dst, rendered)
            rep.act("render", rel, "替换残留占位符")
        # 已填写：模板本身（未渲染）比上一版变了才入语义改写队列；上一版取不到 ⇒ 只保护、不入队
        if was_aidp and previous_template is not None and template_changed \
                and L.enqueue(root, rel, src / tpl):
            rep.act("queue", rel, "项目已填写的记忆文件，新版骨架待语义合并")
    readme_src, readme = src / "README.md", root / "memory/README.md"
    home = runtime_home_for(agents)
    data = render_home_bytes(readme_src.read_bytes(), home)
    if not readme.exists():
        write_if_diff(readme, data)
        L.uf_record(root, "memory/README.md", data)
        rep.act("create", "memory/README.md")
    elif was_aidp:
        sync_delivered_file(root, "memory/README.md", readme_src, "assets/memory/README.md",
                            bk, rep, home=home)
    elif readme.read_bytes() != data:
        rep.note("memory/README.md 已存在且非 AIDP 版本，保留原文")


def sync_root_files(root: Path, ctx: dict, agents, rep: Report, bk: "Backup"):
    readme = root / "README.md"
    home = runtime_home_for(agents)
    if not readme.exists():
        body = L.render((L.ASSETS / "root/README.md.tpl").read_text(encoding="utf-8"), ctx)
        L.write_text_lf(readme, body.replace("{{AIDP_HOME}}", home))
        rep.act("create", "README.md")
    else:
        try:
            original = readme.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            rep.warn("README.md 不是 UTF-8，保留原文件，跳过运行路径归一")
        else:
            refreshed = original
            # ⛔ 顺序必须「长在前」：`.claude/aidp` 要先于 `.claude` 匹配，否则前缀先被换掉、
            #    留下 `/aidp` 尾巴。历史两种嵌套形态与当前两种平铺形态都要能归一。
            for old_home in (".claude/aidp", ".agents/aidp", ".aidp",
                             *sorted(runtime_layout.RUNTIME_HOME.values())):
                if old_home != home:
                    refreshed = refreshed.replace(
                        f"python3 {old_home}/scripts/aidp_scheduler.py",
                        f"python3 {home}/scripts/aidp_scheduler.py")
                    refreshed = refreshed.replace(f"├── {old_home}/", f"├── {home}/")
            if refreshed != original:
                bk.save("README.md")
                L.write_text_lf(readme, refreshed)
                rep.act("update", "README.md", "仅归一调度命令与运行目录示例")
    env = root / "env/.env"
    if not env.exists():
        _mkdir(env.parent, parents=True, exist_ok=True)
        with L.file_mutation(env):
            shutil.copyfile(L.ASSETS / "root/env.tpl", env)
        rep.act("create", "env/.env")
    gi = root / ".gitignore"
    have = gi.read_text(encoding="utf-8") if gi.exists() else None
    want = L.merge_gitignore(have, (L.ASSETS / "root/gitignore.tpl").read_text(encoding="utf-8"),
                             aidp_config.project_visibility(root)["effective"])
    if have != want:
        bk.save(".gitignore")
        L.write_text_lf(gi, want)
        rep.act("create" if have is None else "update", ".gitignore", "AIDP 托管区")


def sync_memory_file(root: Path, agents, ctx: dict, decision: str, was_aidp: bool, rep: Report, bk: "Backup",
                     previous_template=None):
    """项目记忆正文恒落 `AGENTS.md`，`CLAUDE.md` 恒为一行 `@AGENTS.md` 薄壳（与 Agent 组合无关）。

    旧项目三种形态在此统一（含同版本 fill）：只有 CLAUDE.md 正文 → 迁入 AGENTS.md；只有 AGENTS.md 正文 → 保持，
    CLAUDE.md 非薄壳的另有内容并入「项目自定义」段；两份并存且不同 → AIDP 形态那份为主（都是 AIDP 形态或都不是时
    以 AGENTS.md 为主），另一份的非重复内容并入「项目自定义」段并入语义改写队列。覆盖前一律走 Backup 备份。
    """
    home = runtime_home_for(agents)
    installed_template = root / home / "skills" / L.SKILL_NAME / L.MEMORY_TPL_REL
    bodies = _check_memory_bodies(root)
    if len(bodies) == 2 and bodies["AGENTS.md"] == bodies["CLAUDE.md"]:
        # 相同正文可安全归一；否则主正文升级后会与遗留副本产生假冲突。
        bk.save("CLAUDE.md")
        L.write_text_lf(root / "CLAUDE.md", agent_adapter.SHELL_BODY)
        rep.act("update", "CLAUDE.md", "相同正文归一为 AGENTS.md 导入薄壳")
        del bodies["CLAUDE.md"]
    folds = []
    if len(bodies) == 2 and any(L.looks_like_aidp_body(b) for b in bodies.values()):
        # 至少一份是 AIDP 形态：它作主正文，另一份非重复内容稍后并入「项目自定义」段。
        primary = "CLAUDE.md" if (L.looks_like_aidp_body(bodies["CLAUDE.md"])
                                  and not L.looks_like_aidp_body(bodies["AGENTS.md"])) else "AGENTS.md"
        other = "AGENTS.md" if primary == "CLAUDE.md" else "CLAUDE.md"
        folds.append((other, bodies[other]))
        bodies = {primary: bodies[primary]}
    _sync_main_memory(root, agents, ctx, decision, was_aidp, rep, bk, previous_template, bodies)
    if folds:
        _fold_other_memory(root, rep, bk, folds, installed_template)


def _fold_other_memory(root: Path, rep: Report, bk: "Backup", folds: list, installed_template: Path):
    """另一份记忆文件的非重复内容并入 AGENTS.md「项目自定义」段；CLAUDE.md 最终为薄壳。幂等：已含的行不重复追加。"""
    target = root / "AGENTS.md"
    text = original = L.read_text(target)
    merged_from = []
    for name, body in folds:
        text, changed = migrate.merge_other_into_custom(text, name, body)
        if changed:
            merged_from.append(name)
    if text != original:
        bk.save("AGENTS.md")
        L.write_text_lf(target, text)
        rep.act("merge", "AGENTS.md", "另一份记忆文件的非重复内容并入「项目自定义」段：" + "、".join(merged_from))
        if L.enqueue(root, "AGENTS.md", installed_template):
            rep.act("queue", "AGENTS.md", "复核「项目自定义」段：去重、与 AIDP 约定冲突项交用户裁决")
    for name, _body in folds:
        if name == "CLAUDE.md":
            bk.save("CLAUDE.md")
            L.write_text_lf(root / "CLAUDE.md", agent_adapter.SHELL_BODY)
            rep.act("update", "CLAUDE.md", "已并入 AGENTS.md，转换导入薄壳")
        elif not merged_from:
            rep.note("原 AGENTS.md 的内容已被 CLAUDE.md 主正文包含，未重复并入")


PRISTINE_MEMORY_LABEL = "pristine:main-memory"


def _record_main_memory(root: Path, template_bytes: bytes, rendered: str, merged: str):
    """合并后登记指纹台账；受管区恰为新模板渲染结果时另记「未被项目改动」证据。

    ⛔ 只有脚手架自己写出（或确定性合并出）的受管区才能记 pristine；`finalize_upgrade` 收口的
    语义改写结果不记，否则项目被接受的受管区改写会被下次升级当作未改动而覆盖。
    """
    managed = L.memory_managed_text(merged).encode("utf-8")
    L.uf_record(root, "template:main-memory", template_bytes)
    L.uf_record(root, "merged:main-memory", managed)
    data = L._uf_load(root)
    if L.memory_managed_text(merged) == L.memory_managed_text(rendered):
        L.uf_record(root, PRISTINE_MEMORY_LABEL, managed)
    elif PRISTINE_MEMORY_LABEL in data:
        data.pop(PRISTINE_MEMORY_LABEL)
        L.write_text_lf(root / L.USER_FILLABLE_BASELINE,
                        json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


def _sync_main_memory(root: Path, agents, ctx: dict, decision: str, was_aidp: bool, rep: Report, bk: "Backup",
                      previous_template, bodies: dict):
    tpl_path = L.SKILL_DIR / L.MEMORY_TPL_REL
    rendered = L.render(tpl_path.read_text(encoding="utf-8"), ctx)
    home = runtime_home_for(agents)
    rendered = rendered.replace("{{AIDP_HOME}}", home)
    installed_template = root / home / "skills" / L.SKILL_NAME / L.MEMORY_TPL_REL
    target = L.memory_target(root, agents)
    if not bodies:
        L.write_text_lf(root / target, rendered)
        rep.act("create", target, "项目记忆文件")
        L.uf_record(root, "template:main-memory", tpl_path.read_bytes())
        L.uf_record(root, "merged:main-memory", L.memory_managed_text(rendered).encode("utf-8"))
        L.uf_record(root, PRISTINE_MEMORY_LABEL, L.memory_managed_text(rendered).encode("utf-8"))
        return
    body_file = target if target in bodies else next(iter(bodies))
    is_aidp = L.looks_like_aidp_body(bodies[body_file])
    if is_aidp:
        # 先确定最终正文位（含同版本 fill：旧项目正文在 CLAUDE.md 时也要迁入 AGENTS.md），
        # 避免后续 agent_sync 把待办目标变为薄壳、误判为已改写。
        source_file = body_file
        if body_file != target:
            bk.save(target)
            L.write_text_lf(root / target, bodies[body_file])
            bodies[target] = bodies[body_file]
            body_file = target
            rep.act("merge", target, f"主记忆从 {source_file} 迁入最终正文位")
            if source_file == "CLAUDE.md" and target == "AGENTS.md":
                bk.save("CLAUDE.md")
                L.write_text_lf(root / "CLAUDE.md", agent_adapter.SHELL_BODY)
                rep.act("update", "CLAUDE.md", "完整正文已迁入 AGENTS.md，转换导入薄壳")
        entries = L.queue_entries(root)
        updated = []
        for line in entries:
            parts = line.split("\t", 3)
            if parts[0] == source_file:
                parts[0] = body_file
                if len(parts) > 1:
                    parts[1] = installed_template.relative_to(root).as_posix()
            updated.append("\t".join(parts))
        if updated != entries:
            L.write_text_lf(root / L.REWRITE_QUEUE_FILE, L.QUEUE_HEADER + "\n".join(updated) + "\n")
        if was_aidp and decision != "overwrite":
            recorded = L._uf_load(root).get("template:main-memory")
            if recorded and recorded != L.sha256(tpl_path.read_bytes()):
                rep.warn("同版本 fill 不刷新记忆正文，而脚手架模板正文自上次合并后已变更：要拿到新规则请加 --force"
                         "（受管部分三方合并，保留「项目自定义」段与状态值）；`verify.py` 也会提示")
            return
        # 待改写目标不能被重复升级自动改动，否则 sha256 变化会伪装成已完成语义改写。
        if any(L.parse_queue_entry(e)["target"] == body_file for e in updated):
            rep.note(f"{body_file} 已在语义改写队列，保持正文与入队证据")
            return
        ledger = L._uf_load(root)
        template_bytes = tpl_path.read_bytes()
        managed = L.memory_managed_text(bodies[body_file]).encode("utf-8")
        if (ledger.get("template:main-memory") == L.sha256(template_bytes)
                and ledger.get("merged:main-memory") == L.sha256(managed)):
            return  # 已合并/显式确认过的同一骨架，无改写需求。
        if ledger.get(PRISTINE_MEMORY_LABEL) == L.sha256(managed):
            # 受管区与脚手架上次亲手写入的逐字节一致 ⇒ 项目没改过受管区，无需旧模板也能确定性刷新，不入队。
            # （旧模板快照可能已被先行同步的新 skill 包覆盖；状态值与「项目自定义」段由合并保留。）
            merged = L.merge_memory_upgrade(bodies[body_file], rendered, bodies[body_file])
            if merged != bodies[body_file]:
                bk.save(body_file)
                L.write_text_lf(root / body_file, merged)
                rep.act("merge", body_file, "受管区未被项目改动，按新模板刷新，保留状态值与自定义")
            _record_main_memory(root, template_bytes, rendered, merged)
            return
        if previous_template is None:
            previous_template = _prev_delivered(root, L.MEMORY_TPL_REL)
        recorded = ledger.get("template:main-memory")
        if previous_template is None and recorded == L.sha256(template_bytes):
            previous_template = template_bytes  # 指纹证明当前模板就是已安装基线（含从安装位自执行）。
        if previous_template is not None and recorded and recorded != L.sha256(previous_template):
            previous_template = None  # 已安装快照不属于上次合并的模板，不能拿它抹掉项目内容。
        previous = (L.render(previous_template.decode("utf-8"), ctx).replace("{{AIDP_HOME}}", home)
                    if previous_template is not None else None)
        evidence = []
        merged = L.merge_memory_upgrade(bodies[body_file], rendered, previous, evidence)
        if evidence:
            L.enqueue(root, body_file, installed_template, evidence=evidence)
            rep.act("queue", body_file, "主记忆含模板外修改或缺旧基线；正文保留，差异证据待语义合并")
            return
        if merged != bodies[body_file]:
            bk.save(body_file)
            L.write_text_lf(root / body_file, merged)
            rep.act("merge", body_file, "按旧模板合并，保留状态散文、自定义与独立项目补充")
        _record_main_memory(root, template_bytes, rendered, merged)
        return
    bk.save(target)
    L.write_text_lf(root / target, migrate.merge_custom(rendered, bodies))
    rep.act("merge", target, "原记忆文件内容并入「项目自定义」段：" + "、".join(sorted(bodies)))
    L.enqueue(root, target, installed_template)
    rep.act("queue", target, "复核「项目自定义」段：去重、与 AIDP 约定冲突项交用户裁决")
    if "CLAUDE.md" in bodies and target == "AGENTS.md":
        # 本次 merge_custom 已逐来源保全纯项目正文，凭该次实际合并才转换薄壳。
        # 不把「看起来包含某些文字」当作旧模板已合并的凭据。
        bk.save("CLAUDE.md")
        L.write_text_lf(root / "CLAUDE.md", agent_adapter.SHELL_BODY)
        rep.act("update", "CLAUDE.md", "原正文已合并到 AGENTS.md 项目自定义段，转换导入薄壳")


# ── 导航 README / .gitkeep ─────────────────────────────────────────────────
def _nav_body(directory: Path, policy) -> str:
    children = sorted(p.name for p in directory.iterdir() if p.is_dir() and not p.name.startswith("."))
    lines = [f"# {directory.name}", "", "本目录是导航枢纽，下列子目录各自承载一类内容。", "", "## 子目录", ""]
    for c in children:
        if c in NAV_PURPOSES:
            purpose = NAV_PURPOSES[c]
        elif L.VERSION_RE.match(c):
            purpose = f"{c} 版本的产出"
        elif directory.parent.name == "memory" or directory.parent.parent.name in ("implementation",):
            purpose = f"开发者 {c} 的个人记录"
        else:
            purpose = "用途待补充"
        lines.append(f"- `{c}/` — {purpose}")
    return "\n".join(lines) + "\n"


def ensure_nav_readmes(root: Path, rep: Report):
    try:
        policy = L.load_project_module("readme_policy")
    except ImportError as e:
        rep.warn(f"导航 README 跳过：{e}")
        return
    for top in ("docs", "memory"):
        base = root / top
        if not base.is_dir():
            continue
        for d in [base] + sorted(p for p in base.rglob("*") if p.is_dir()):
            if any(x.startswith(".") for x in d.relative_to(root).parts):
                continue
            if (d / "README.md").exists():
                continue
            decision = policy.is_readme_required_directory(d, None, root=root)
            if decision.get("required") and decision.get("reason") == "navigation-hub":
                L.write_text_lf(d / "README.md", _nav_body(d, policy))
                rep.act("create", f"{rel_of(root, d)}/README.md", "导航 README")


def manage_gitkeep(root: Path, dirs, rep: Report):
    for rel in dirs:
        d = root / rel
        if d.is_dir() and not any(d.iterdir()):
            with L.file_mutation(d / ".gitkeep"):
                (d / ".gitkeep").touch()
    for rel in dirs:
        d = root / rel
        while d != root and d.is_dir():
            gk = d / ".gitkeep"
            if gk.exists() and any(p.name != ".gitkeep" for p in d.iterdir()):
                with L.file_mutation(gk):
                    gk.unlink()
            d = d.parent


# ── Agent 依赖与 agent_sync ─────────────────────────────────────────────────
def _bounded_detail(value) -> str:
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if len(text) > DSH_PLUGIN_DETAIL_LIMIT:
        return text[:DSH_PLUGIN_DETAIL_LIMIT - 1].rstrip() + "…"
    return text


def _dsh_run(command, timeout: int):
    """跑一条 dsh 子命令。返回 (returncode, stdout, stderr, failure)；failure 非空表示进程没跑起来。"""
    try:
        p = subprocess.run(list(command), capture_output=True, text=True,
                           stdin=subprocess.DEVNULL, timeout=timeout,
                           env=_native_child_env(), **L.TEXT_IO)
    except subprocess.TimeoutExpired as exc:
        return None, "", _bounded_detail(exc.stderr or exc.stdout), f"超时 {timeout} 秒"
    except OSError as exc:
        return None, "", _bounded_detail(exc), f"{type(exc).__name__}：{_bounded_detail(exc)}"
    return p.returncode, p.stdout or "", p.stderr or "", ""


def _dsh_normalize_name(token: str) -> str:
    """把一个清单 token 归一成扩展名：剥引号 → 取最后一段路径/命名空间 → 去掉 `@版本`。"""
    token = str(token).strip().strip("\"'`,;|()[]{}")
    token = token.rsplit("/", 1)[-1].rsplit(":", 1)[-1]
    return token.split("@", 1)[0].strip().lower()


def _dsh_names_from_json(text: str):
    """从 `list --json` 输出里收集扩展名；不是合法 JSON 返回 None（交给文本回落）。"""
    try:
        data = json.loads(text)
    except ValueError:
        return None
    names, stack = set(), [data]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            for key, value in node.items():
                if isinstance(value, str) and key.lower() in {"name", "id", "package", "plugin",
                                                              "source", "spec", "ref"}:
                    names.add(_dsh_normalize_name(value))
                else:
                    stack.append(value)
        elif isinstance(node, list):
            stack.extend(node)
        elif isinstance(node, str):
            names.add(_dsh_normalize_name(node))
    return {n for n in names if n}


def _dsh_names_from_text(text: str) -> set:
    """容错解析人读清单：逐行逐 token 归一后收集，⛔ 不写依赖固定列宽/表头的脆正则。"""
    names = set()
    for raw in text.splitlines():
        line = raw.strip()
        if not line or set(line) <= set("-=+*_ |"):
            continue
        for token in re.split(r"[\s,;|]+", line):
            name = _dsh_normalize_name(token)
            if name:
                names.add(name)
    return names


def _dsh_installed_plugins():
    """profile=web 已装扩展名集合；返回 (names, detail)，names 为 None = 状态无从判断。"""
    # ① 优先机器可读：CLI 不支持 `--json` 时它会非零退出或吐非 JSON，两种都安静回落到 ② 文本清单
    code, out, _err, _failure = _dsh_run(DSH_PLUGIN_LIST_JSON, DSH_PLUGIN_PROBE_TIMEOUT)
    if code == 0 and out.strip():
        names = _dsh_names_from_json(out)
        if names is not None:
            return names, "list --json"
    code, out, err, failure = _dsh_run(DSH_PLUGIN_LIST, DSH_PLUGIN_PROBE_TIMEOUT)
    if failure:
        return None, failure
    if code != 0:
        return None, f"exit {code}：{_bounded_detail(err or out)}"
    return _dsh_names_from_text(out), "list"


def _dsh_cli_diagnostics(exception_kind: str = "") -> str:
    """CLI 探测诊断串。

    脱敏口径：只报 `platform`、PATH **条目数**与 `which(dsh)` 是否命中，
    ⛔ 绝不外显 PATH 原文或解析出的绝对路径（其中常含用户名与私有目录）；
    子进程输出一律先过 `_bounded_detail` 压成单行并截断到 300 字符。
    """
    entries = [x for x in os.environ.get("PATH", "").split(os.pathsep) if x.strip()]
    found = shutil.which("dsh")
    parts = [f"platform={sys.platform}",
             f"PATH 条目 {len(entries)} 个（已脱敏，不外显具体路径）",
             f"which(dsh)={'命中' if found else '未命中'}"]
    if exception_kind:
        parts.append(f"异常={exception_kind}")
    return "；".join(parts)


def install_dsh_command_plugin(mode: str, agents, rep: Report):
    """DSH 的 commands 与嵌套 SKILL 扩展：**先探测状态，再决定是否安装**。

    ⛔ 铁律：「本进程调不起 dsh」≠「扩展没装」。Windows 上 `dsh` 往往是 PowerShell 上的
    shim，Python 子进程一句 OSError [WinError 2] 就找不到它，而同一台机器 `dsh plugin
    --profile web list` 里明明有 `dsh-agent-extension@0.1.4`。所以状态机只允许这些取值：

      already-installed  profile=web 已有目标扩展 → 不执行 add，走 INFO 不是 WARN
      installed          本次 add 成功且**复查清单命中**
      not-installed      add 返回 0，但复查清单里仍没有目标扩展（不得当成可用）
      cli-unavailable    PATH 里找不到 dsh 可执行文件 → 安装状态**未验证**
      unknown            dsh 在，但版本/清单探测失败 → 安装状态**无从判断**
      install-failed     add 非零退出 / 超时 / 起不来

    诊断信息的脱敏口径见 `_dsh_cli_diagnostics`。
    """
    if "dsh" not in agents:
        return None
    if not shutil.which("dsh"):
        rep.warn(f"当前子进程无法定位 dsh 可执行文件，插件实际安装状态**未验证**（未验证 ⛔ 不等于扩展缺失）："
                 f"{_dsh_cli_diagnostics()}。若 dsh 在你的终端里可用，请自行确认："
                 f"{' '.join(DSH_PLUGIN_LIST)}；需要时手工执行：{DSH_COMMAND_PLUGIN_RETRY}")
        return "cli-unavailable"
    code, out, err, failure = _dsh_run(DSH_PLUGIN_VERSION, DSH_PLUGIN_PROBE_TIMEOUT)
    if code != 0:
        reason = failure or f"exit {code}：{_bounded_detail(err or out)}"
        rep.warn(f"已定位 dsh，但 `{' '.join(DSH_PLUGIN_VERSION)}` 未成功（{reason}）；"
                 f"插件实际安装状态无从判断：{_dsh_cli_diagnostics()}；"
                 f"请手工复核：{' '.join(DSH_PLUGIN_LIST)}")
        return "unknown"
    version = _bounded_detail(out or err)
    installed, detail = _dsh_installed_plugins()
    if installed is None:
        rep.warn(f"dsh {version} 可用，但读不出 profile=web 扩展清单（{detail}），"
                 f"插件实际安装状态无从判断；请手工复核：{' '.join(DSH_PLUGIN_LIST)}")
        return "unknown"
    if DSH_PLUGIN_NAME in installed:
        rep.note(f"DSH 扩展 {DSH_PLUGIN_NAME} 已在 profile=web（dsh {version}），本次不执行 add")
        return "already-installed"
    code, out, err, failure = _dsh_run(DSH_COMMAND_PLUGIN, DSH_COMMAND_PLUGIN_TIMEOUT)
    if code != 0:
        reason = failure or f"exit {code}"
        extra = _bounded_detail(err or out)
        rep.warn(f"DSH 命令插件安装失败（{reason}）" + (f"：{extra}" if extra else "")
                 + f"；请手工重试：{DSH_COMMAND_PLUGIN_RETRY}")
        return "install-failed"
    confirmed, detail = _dsh_installed_plugins()
    if confirmed is None:
        rep.warn(f"DSH 命令插件 add 已返回 0，但复查清单失败（{detail}），无法确认是否真的装上；"
                 f"请手工复核：{' '.join(DSH_PLUGIN_LIST)}")
        return "unknown"
    if DSH_PLUGIN_NAME not in confirmed:
        rep.warn(f"DSH 命令插件 add 返回 0，但 profile=web 清单里仍看不到 {DSH_PLUGIN_NAME}；"
                 f"⛔ 不得据此认为可用，请手工复核：{' '.join(DSH_PLUGIN_LIST)}")
        return "not-installed"
    rep.act("dsh-plugin", DSH_PLUGIN_PACKAGE, "profile=web")
    return "installed"


def _native_child_env():
    env = L.child_env()
    # 事务子进程无需留下安装计划之外的字节码；已有业务缓存不参与回退。
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def run_agent_sync(root: Path, agents, mode: str, rep: Report, strict=False) -> dict:
    home = runtime_home_for(agents)
    script = root / home / "scripts/agent_sync.py"
    if not script.is_file() and not strict:
        script = root / ".aidp/scripts/agent_sync.py"
    if not script.is_file():
        message = f"缺 {home}/scripts/agent_sync.py，跳过 Agent 装配"
        if strict:
            raise RuntimeError(message)
        rep.warn(message)
        return {}
    cmd = [sys.executable, str(script), "--root", str(root), "--agents", ",".join(agents), "--mode", mode]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, env=_native_child_env(), **L.TEXT_IO)
    finally:
        if rep.journal is not None:
            rep.journal.finish(getattr(rep.journal, "adapter_paths", ()))
    try:
        data = json.loads(p.stdout.strip().splitlines()[-1]) if p.stdout.strip() else {}
    except ValueError:
        data = {}
    if p.returncode != 0:
        message = f"agent_sync.py 失败（exit {p.returncode}）：{(p.stderr or p.stdout).strip()[:300]}"
        if strict:
            raise RuntimeError(message)
        rep.warn(message)
    else:
        rep.act("agent-sync", ",".join(agents), f"{len(data.get('actions') or [])} 项（mode={mode}）")
    return data


# ── Agent 原生运行包 ─────────────────────────────────────────────────────────
def _target_runtime_homes(agents) -> set:
    """本次装配会铺出的全部运行根（并存时两个）。"""
    homes = set()
    if "claude" in agents:
        homes.add(runtime_layout.RUNTIME_HOME["claude"])
    if {"codex", "dsh"} & set(agents):
        homes.add(runtime_layout.RUNTIME_HOME["shared"])
    return homes


def runtime_home_for(agents) -> str:
    """本次装配的运行根。单一信源 = `runtime_layout.RUNTIME_HOME`。

    ⛔ 别再就地写 `".agents/aidp" if ... else ".claude/aidp"`：此前全文散了 7 处，
    其中两处还用了另一种等价写法（`list(agents) == ["claude"]`）—— 改运行根时必漏。
    """
    key = "shared" if {"codex", "dsh"} & set(agents) else "claude"
    return runtime_layout.RUNTIME_HOME[key]


def _stale_files(source: Path, dest: Path, home: str, gated: bool) -> list:
    """bundle 渲染结果与已装字节不同的文件（相对运行根）。

    gated=False：不受版本门控目录（`scripts/`），含已装缺失者；
    gated=True：受版本门控目录，只列**已装存在**且字节不同者（缺失者属 unregistered_gated_additions），
    不含用户可填骨架（USER_FILLABLE_CONTRACTS）。
    """
    stale = []
    for relative, path in runtime_layout._source_contract_files(source):
        is_ungated = Path(relative).parts[0] in L.UNGATED_DIRS
        if gated == is_ungated:
            continue
        if gated and (Path(relative).parts[0] not in L.GATED_DIRS or relative in L.USER_FILLABLE_CONTRACTS):
            continue
        have = dest / relative
        if gated and not have.is_file():
            continue
        data = path.read_bytes()
        if runtime_layout._is_text(data):
            data = runtime_layout.render_text(data.decode("utf-8"), home,
                                              template_root=source).encode("utf-8")
        if not have.is_file() or have.read_bytes() != data \
                or runtime_layout._file_mode(have) != runtime_layout._file_mode(path):
            stale.append(relative)
    return sorted(stale)


def _ungated_stale(source: Path, dest: Path, home: str) -> list:
    """不受版本门控的文件差异，含旧 manifest 管理且新版已撤掉的脚本。"""
    stale = set(_stale_files(source, dest, home, gated=False))
    if (dest / runtime_layout.RUNTIME_MANIFEST).is_file():
        manifest = runtime_layout._read_manifest(dest)
        retired = set(manifest["files"]) - _source_runtime_rels(source) - set(manifest.get("user_files", []))
        stale.update(name for name in retired if Path(name).parts[0] in L.UNGATED_DIRS)
    return sorted(stale)


def _gated_stale(source: Path, dest: Path, home: str) -> list:
    """受版本门控目录里，已装字节与 bundle 渲染结果不同的文件（同版本 fill 不会覆盖它们）。"""
    return _stale_files(source, dest, home, gated=True)


def _unregistered_gated_additions(source: Path, dest: Path, manifest: dict) -> list:
    """bundle 里有、已装运行包 manifest 未登记、且项目中不存在的门控契约（相对运行根）。"""
    registered = set(manifest.get("files", {})) | set(manifest.get("user_files", []))
    return sorted(relative for relative, _path in runtime_layout._source_contract_files(source)
                  if Path(relative).parts[0] in L.GATED_DIRS
                  and relative not in registered
                  and not os.path.lexists(dest / relative))


def _runtime_source() -> Path:
    return L.template_aidp() or L.BUNDLE_AIDP


def _source_runtime_rels(source) -> set:
    """真源提供的受管契约相对路径（安装名）。

    ⛔ 真源为 bundle 时 SKILL.md 以 `SKILL.md.in` 遮名存放：与「已装 / 旧 manifest」的安装名对账前
    必须先 `bundle_unmask`（真实 `.aidp/` 树对它是空操作，无条件调用），否则所有 SKILL.md
    都被误判「新版已不提供」。
    """
    return {L.bundle_unmask(rel) for rel, _p in runtime_layout._runtime_files(Path(source))}


def snapshot_runtime_fillable(root: Path) -> dict:
    """安装前保存已吸收的骨架指纹；旧项目补记旧下发件，防重跑误认新件已合并。"""
    ledger = L._uf_load(root)
    baselines = {}
    for home in runtime_layout.RUNTIME_HOME.values():
        for relative in sorted(L.USER_FILLABLE_CONTRACTS):
            label = f"{home}/{relative}"
            baseline = ledger.get(label)
            previous = root / home / "skills" / L.SKILL_NAME / "assets/aidp" / relative
            if baseline is None and (previous.is_file()
                                      or (root / home / runtime_layout.RUNTIME_MANIFEST).is_file()):
                # 无旧模板时用空骨架表示未知，宁可入队复核，不能把新安装等同于已吸收。
                data = previous.read_bytes() if previous.is_file() else b""
                baseline = L.sha256(data)
                L.uf_record(root, label, data)
            baselines[label] = baseline
    return baselines


def sync_runtime_fillable(root: Path, homes: list, baselines: dict, rep: Report):
    """overlay 保留项目原文；只登记骨架或排入现有语义改写队列，绝不拼接内容。"""
    for home in homes:
        manifest = runtime_layout._read_manifest(root / home)
        for relative in sorted(L.USER_FILLABLE_CONTRACTS):
            label = f"{home}/{relative}"
            template = root / home / "skills" / L.SKILL_NAME / "assets/aidp" / relative
            if not template.is_file() or not (root / label).is_file():
                continue
            data = template.read_bytes()
            if relative not in manifest.get("user_files", []) \
                    or baselines.get(label) == L.sha256(data):
                L.uf_record(root, label, data)
            elif L.enqueue(root, label, template):
                rep.act("queue", label, "保留用户填写内容，待语义合并新版运行包骨架")


def _native_namespaces(root: Path, agents: list):
    paths = []
    if "claude" in agents:
        paths.extend((".claude", ".claude/commands",
                      ".claude/skills", ".claude/plugins"))
    if "codex" in agents or "dsh" in agents:
        paths.extend((".agents", ".agents/skills"))
    if "codex" in agents:
        paths.extend((".codex", ".codex/skills", ".codex/skills/aidp"))
    if "dsh" in agents:
        paths.extend((".dsh", ".dsh/commands"))
    for rel in paths:
        current = root
        for part in Path(rel).parts:
            current /= part
            if current.is_symlink() or (current.exists() and not current.is_dir()):
                raise ValueError(f"Agent namespace 不是项目内真实目录：{current}")
    for agent in KNOWN_AGENTS:
        disabled = root / MARKER_DIRS[agent] / DISABLED_AGENT_MARK
        if os.path.lexists(disabled) and (disabled.is_symlink() or not disabled.is_file()
                                           or disabled.read_text(encoding="utf-8") != "disabled\n"):
            raise ValueError(f"Agent 禁用标记含用户内容，拒绝修改：{disabled}")
    # 历史嵌套形态（`.claude/aidp`）若还在，同样要求受管 manifest 才允许接管；
    # 新形态的运行根是 `.claude` / `.agents` 本身，它天然含别人的东西，不能按这条判。
    for rel in (".claude/aidp", ".agents/aidp"):
        target = root / rel
        if target.is_dir() and not (target / runtime_layout.RUNTIME_MANIFEST).is_file():
            raise ValueError(f"旧运行目录没有受管 manifest，拒绝接管：{target}")


def _preflight_native_entries(root: Path, agents: list, source: Path):
    targets = []
    commands = (p.stem for p in (source / "commands").glob("*.md")
                if p.stem.upper() != "README")
    for name in commands:
        if "claude" in agents:
            if f"{runtime_layout.RUNTIME_HOME['claude']}/commands" != ".claude/commands":
                targets.append(root / ".claude/commands" / f"{name}.md")
        if "codex" in agents:
            targets.append(root / ".codex/skills/aidp" / name)
        if "dsh" in agents:
            targets.append(root / ".dsh/commands" / f"{name}.md")
    # ⛔ 恒等落点不进预登记：运行根降层之后 `.claude/skills` / `.agents/skills` 既是 Agent 的
    #    发现位、又是运行包自己的 skills 目录 —— 那里的条目由 render_runtime 铺出，天然没有
    #    适配层的生成标记。把它们当"待写入的适配入口"预检，必然一律判成"已有用户内容"。
    def _adapter_rel(agent_home: str, sub: str) -> str:
        return f"{agent_home}/{sub}"

    _identity = {f"{home}/skills" for home in runtime_layout.RUNTIME_HOME.values()}
    _identity |= {f"{home}/commands" for home in runtime_layout.RUNTIME_HOME.values()}
    _identity |= {f"{home}/plugins" for home in runtime_layout.RUNTIME_HOME.values()}
    for skill in (source / "skills").iterdir():
        if not (skill / "SKILL.md").is_file() or skill.name == L.SKILL_NAME:
            continue
        if "claude" in agents and _adapter_rel(".claude", "skills") not in _identity:
            targets.append(root / ".claude/skills" / skill.name)
        if {"codex", "dsh"} & set(agents) and _adapter_rel(".agents", "skills") not in _identity:
            targets.append(root / ".agents/skills" / skill.name)
    for plugin in (source / "plugins").iterdir():
        if not plugin.is_dir():
            continue
        if "claude" in agents and ".claude/plugins" not in _identity:
            targets.append(root / ".claude/plugins" / plugin.name)
        if {"codex", "dsh"} & set(agents) and (plugin / "skills").is_dir() \
                and ".agents/skills" not in _identity:
            targets.append(root / ".agents/skills" / plugin.name)
    if "claude" in agents:
        targets.append(root / ".claude/skills" / L.SKILL_NAME)
    if {"codex", "dsh"} & set(agents):
        targets.append(root / ".agents/skills" / L.SKILL_NAME)
    for target in targets:
        if not os.path.lexists(target):
            continue
        marker = target / ".aidp-scaffold-generated"
        if target.name == L.SKILL_NAME and (marker.is_file() or _is_self_skill_target(target)):
            continue
        if target.parent.name == "commands":
            ledger = target.parent / agent_adapter.GENERATED_FILE
            if ledger.is_file():
                try:
                    records = agent_adapter._command_ledger(ledger)
                    if target.name in records:
                        agent_adapter._check_command(
                            root, target, records[target.name], source / "commands" / target.name)
                        continue
                except SystemExit as exc:
                    raise ValueError(str(exc)) from exc
        if not agent_adapter._is_generated(target, root):
            raise ValueError(f"Agent 入口已有用户内容，拒绝覆盖：{target}")


def _preflight_native_adapter(root: Path, agents: list, source: Path):
    old_source = agent_adapter.RUNTIME_ROOT
    old_expected = agent_adapter.EXPECTED_RUNTIME_REL
    try:
        agent_adapter.RUNTIME_ROOT = source
        # 预检期运行包还没铺出，探测不到；直接告知本次**全部**目标运行根。
        # ⛔ 必须是集合：Claude 与 Codex/DSH 并存时要装两个运行包，只告知其一会让
        #    另一个的目录被当成"真适配位"，预检把运行包将要铺出的条目判成用户内容拒绝覆盖。
        agent_adapter.EXPECTED_RUNTIME_REL = _target_runtime_homes(agents)
        plugins = agent_adapter._plugin_dirs(root)
        plugin_skills = agent_adapter._plugin_skill_dirs(plugins)
        public = agent_adapter._base_skill_dirs(root)
        commands = {path.stem for path in agent_adapter._command_files(root)}
        public_names = agent_adapter._declared_skill_names(public)
        plugin_names = {plugin.name for plugin in plugins if (plugin / "skills").is_dir()}
        if set(public) & plugin_names or public_names & set(plugin_skills) \
                or commands & (public_names | set(plugin_skills)):
            raise ValueError("命令、公共 SKILL 与插件名称冲突")
        servers = agent_adapter._plugin_servers(plugins)
        agent_adapter._validate_adapter_namespaces(root, plugins)
        agent_adapter._validate_targets(root, agents, plugins, plugin_skills)
        agent_adapter._validate_hooks(root, agents)
        agent_adapter._validate_claude_plugins(root, plugins if "claude" in agents else [])
        if "codex" in agents:
            agent_adapter._validate_codex_mcp(root, servers)
        if "dsh" in agents:
            agent_adapter._validate_dsh_mcp(root, servers)
    except SystemExit as exc:
        raise ValueError(str(exc)) from exc
    finally:
        agent_adapter.RUNTIME_ROOT = old_source
        agent_adapter.EXPECTED_RUNTIME_REL = old_expected


def _is_self_skill_target(target: Path) -> bool:
    """安装目标就是本次正在执行的脚手架 skill 自身。

    下游把 skill 装在项目自己的 `.agents/skills/aidp-code-engineer/`（或 `.claude/skills/…`）里跑
    init 时，「安装源」与「安装目标」是同一个目录。它按定义不是用户内容 —— 它就是本次执行的真源，
    所以不该被「无 `.aidp-scaffold-generated` 标记即拒绝覆盖」挡住。仍然要求它长得像脚手架 skill，
    免得把一个恰好同名的用户目录误判成自举源；对真正的用户目录，标记判定原样保留。
    """
    try:
        if target.resolve() != L.SKILL_DIR.resolve():
            return False
    except OSError:
        return False
    return (target / "SKILL.md").is_file() and (target / "scripts/scaffold.py").is_file()


def _skill_tree_state(directory: Path) -> dict:
    """脚手架 SKILL 目录的受管状态：⛔ 剔除 `__pycache__` / `*.pyc`。

    ★ 幂等性铁律：下游是**跑着这份已安装的 skill** 去执行 scaffold 的，import 会就地落下
    `__pycache__/`。若把它算进比较，则「同版本第二次 upgrade」永远 `existing != desired`，
    每跑一次就多备份一次整个 skill（近 10MB）、多刷一次受管副本。字节码缓存既不是用户内容、
    也不是受管契约（journal 的 `expect_tree` 早已按同一口径排除），故比较时一并忽略。
    """
    return {rel: value for rel, value in _complete_tree_state(directory).items()
            if "__pycache__" not in rel.split("/") and not rel.endswith(".pyc")}


def _install_native_skill(root: Path, agents: list, rep: Report, bk: Backup):
    _claude_home = runtime_layout.RUNTIME_HOME["claude"]
    _shared_home = runtime_layout.RUNTIME_HOME["shared"]
    for rel, home in ((".claude/skills", _claude_home) if "claude" in agents else (None, None),
                      (".agents/skills", _shared_home) if {"codex", "dsh"} & set(agents)
                      else (None, None)):
        if rel is None:
            continue
        target = root / rel / L.SKILL_NAME
        marker = target / ".aidp-scaffold-generated"
        if os.path.lexists(target) and (target.is_symlink()
                                        or not (marker.is_file() or _is_self_skill_target(target))):
            raise ValueError(f"脚手架 SKILL 目标是用户内容，拒绝覆盖：{target}")
        _mkdir(target.parent, parents=True, exist_ok=True)
        replace = rep.journal.replace if rep.journal is not None else os.replace
        with tempfile.TemporaryDirectory(prefix=".aidp-skill-stage-", dir=target.parent) as td:
            stage = Path(td) / L.SKILL_NAME
            shutil.copytree(L.SKILL_DIR, stage, symlinks=True,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            # 不随安装下发的子树按 `SELF_INSTALL_EXCLUDE` 剔除。⛔ 别把这份清单再抄一遍进
            # `ignore_patterns`：那是按 basename 匹配的，既表达不了 `scripts/tests/` 这种路径，
            # 又会和常量各说一套——漏掉一边的后果是把模板单测/下游模板真源也装到下游去。
            for _rel in L.SELF_INSTALL_EXCLUDE:
                victim = stage / _rel.rstrip("/")
                if victim.is_dir():
                    shutil.rmtree(victim)
                elif victim.exists():
                    victim.unlink()
            skill_file = stage / "SKILL.md"
            L.write_text_lf(skill_file,
                            skill_file.read_text(encoding="utf-8").replace("{{AIDP_HOME}}", home))
            L.write_text_lf(stage / ".aidp-scaffold-generated", "aidp-code-engineer\n")
            desired = _skill_tree_state(stage)
            if any(entry[0] == "link" for entry in desired.values()):
                raise ValueError(f"脚手架 SKILL 真源包含符号链接，拒绝安装：{L.SKILL_DIR}")
            existing = _skill_tree_state(target) if target.is_dir() else None
            if existing == desired:
                continue
            previous = Path(td) / "previous"
            if existing is not None:
                saved = bk.save_tree(f"{rel}/{L.SKILL_NAME}")
                if saved is None or _skill_tree_state(saved) != existing:
                    raise RuntimeError(f"脚手架 SKILL 完整备份失败：{target}")
                replace(target, previous)
            try:
                replace(stage, target)
            except Exception:
                if previous.exists() and not os.path.lexists(target):
                    replace(previous, target)
                raise
            rep.act("install", f"{rel}/{L.SKILL_NAME}/", "脚手架 SKILL 受管刷新")


def _preflight_native_project_paths(root: Path, version: str, user: str):
    directories = {"docs", "memory", "env", "code", "scripts"}
    directories.update(rel for rel in L.skeleton_dirs(root, version, user)
                       if rel and not rel.startswith(".aidp/"))
    directories.update((Path("docs") / rel).parent.as_posix()
                       for rel, _source in L.iter_files(L.ASSETS / "docs"))
    for rel in sorted(directories):
        current = root
        for part in Path(rel).parts:
            current /= part
            if current.is_symlink():
                raise ValueError(f"项目目录包含 symlink，拒绝写入：{current}")
            if current.exists() and not current.is_dir():
                raise ValueError(f"项目目录不是目录，拒绝写入：{current}")
    for base_name in ("docs", "memory"):
        base = root / base_name
        if base.is_dir():
            for path in base.rglob("*"):
                if path.is_symlink():
                    raise ValueError(f"项目目录包含 symlink，拒绝写入：{path}")
    files = {"README.md", "AGENTS.md", "CLAUDE.md", ".gitignore",
             L.USER_FILLABLE_BASELINE, L.REWRITE_QUEUE_FILE,
             "memory/aidp-config.yaml", "memory/README.md", "env/.env"}
    files.update(f"docs/{rel}" for rel, _source in L.iter_files(L.ASSETS / "docs"))
    files.update(rel for _tpl, rel in L.MEMORY_TEMPLATES)
    for rel in sorted(files):
        target = root / rel
        if target.is_symlink():
            raise ValueError(f"项目文件是 symlink，拒绝写入：{target}")
        if target.exists() and not target.is_file():
            raise ValueError(f"项目文件不是普通文件，拒绝写入：{target}")
        if target.is_file() and target.stat().st_nlink > 1:
            raise ValueError(f"项目文件是硬链接，拒绝写入：{target}")


class _NativeInstallJournal:
    """仅保护实际写集。目录只记自身；只有整项移动/删除才展开那一项。"""

    def __init__(self, root: Path, managed: set):
        self.root, self.managed = root, managed
        self.backup = Path(tempfile.mkdtemp(prefix=_recovery_prefix(root), dir=root.parent))
        self.before, self.after = {}, {}
        # 已登记路径的后代索引：`_descendants[祖先] = {已登记的后代}`。
        # ⛔ 祖先/后代判定不能写成 `for p in self.before: ... p in relative.parents`：
        #    `relative.parents` 是路径序列，`in` 逐项 __getitem__；一次 init 有 20 万次这样的判定，
        #    实测吃掉了约 9 秒（占单次安装耗时的七成）。登记时顺手把每条路径挂到它的**所有**祖先下，
        #    查询就退化成一次字典命中。
        self._descendants = {}
        self.observation_errors = []
        self.replace_error = None
        (self.backup / "recovery.json").write_text(json.dumps({
            "root": str(root.resolve()), "status": "in-progress", "recovery_required": True,
            "unrestored": [], "entries": []}), encoding="utf-8")
        self.migration_evidence = None
        self.migration_stage = "backup"

    def _target(self, path):
        path = Path(path)
        target = path if path.is_absolute() else self.root / path
        try:
            relative = target.relative_to(self.root)
        except ValueError:
            return None
        if not relative.parts or relative.parts[0] not in self.managed:
            return None
        if any(part.startswith(".aidp-skill-stage-") for part in relative.parts):
            return None
        return target

    @staticmethod
    def state(path):
        try:
            info = path.lstat()
        except FileNotFoundError:
            return None
        mode = stat.S_IMODE(info.st_mode)
        if stat.S_ISLNK(info.st_mode):
            return ("link", mode, os.readlink(path))
        if stat.S_ISDIR(info.st_mode):
            return ("dir", mode)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"事务目标不是普通文件：{path}")
        return ("file", mode, L.sha256(path.read_bytes()))

    def _preflight(self, target):
        parent = target.parent
        while not parent.exists():
            parent = parent.parent
        if not parent.is_dir() or not os.access(parent, os.W_OK | os.X_OK):
            raise PermissionError(f"事务目标父目录不可写：{parent}")
        if target.is_file() and not target.is_symlink():
            if target.stat().st_nlink > 1:
                raise ValueError(f"事务目标是硬链接：{target}")
            if not os.access(target, os.W_OK):
                raise PermissionError(f"事务目标不可写：{target}")

    def expect(self, path):
        target = self._target(path)
        if target is None:
            return
        relative = target.relative_to(self.root)
        self._preflight(target)
        # 只沿父链登记缺失目录，不遍历任何业务目录。
        for parent in reversed(target.parents):
            if parent == self.root or self.root not in parent.parents:
                continue
            if not os.path.lexists(parent):
                pending = parent.relative_to(self.root)
                if pending not in self.before:
                    self.before[pending] = None
                    self._index_descendant(pending)
        if relative in self.before:
            return
        previous = self.state(target)
        if previous is not None and previous[0] != "dir":
            saved = self.backup / relative
            saved.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target, saved, follow_symlinks=False)
        self.before[relative] = previous
        self._index_descendant(relative)

    def _index_descendant(self, relative):
        for ancestor in relative.parents:
            if not ancestor.parts:
                return
            self._descendants.setdefault(ancestor, set()).add(relative)

    def _related(self, relative):
        """与 `relative` 共命运的已登记路径：自身、全部后代、全部已登记的祖先。"""
        related = {relative} if relative in self.before else set()
        related |= self._descendants.get(relative, set())
        for ancestor in relative.parents:
            if ancestor in self.before:
                related.add(ancestor)
        return related

    def expect_tree(self, destination: Path, source: Path, include=None):
        self.expect(destination)
        for path in source.rglob("*"):
            relative = path.relative_to(source)
            if include is None or include(relative):
                self.expect(destination / L.bundle_unmask(relative.as_posix()))

    def capture_tree(self, target):
        self.expect(target)
        if target.is_dir() and not target.is_symlink():
            for path in target.rglob("*"):
                self.expect(path)

    def finish(self, paths):
        for relative in paths:
            try:
                self.after[relative] = self.state(self.root / relative)
            except Exception as exc:
                self.after[relative] = ("unreadable",)
                self.observation_errors.append({"path": relative.as_posix(), "error": str(exc)})

    @contextmanager
    def mutation(self, path):
        target = self._target(path)
        if target is None:
            yield
            return
        self.expect(target)
        relative = target.relative_to(self.root)
        paths = {relative, *(p for p in relative.parents if p in self.before)}
        try:
            yield
        finally:
            self.finish(paths)

    def replace(self, source, destination):
        source, destination = Path(source), Path(destination)
        touched = set()
        for path in (source, destination):
            if self._target(path) is not None:
                self.capture_tree(path)
                touched |= self._related(path.relative_to(self.root))
        if self._target(destination) is not None and source.is_dir():
            self.expect_tree(destination, source)
            touched |= self._related(destination.relative_to(self.root))
        try:
            os.replace(source, destination)
        except BaseException as exc:
            if self.replace_error is None:
                self.replace_error = exc
            raise
        finally:
            self.finish(touched)

    def remove(self, target, operation):
        self.capture_tree(target)
        relative = target.relative_to(self.root)
        paths = self._related(relative)
        try:
            operation(target)
        finally:
            self.finish(paths)

    def rollback(self, original_error, secondary_error=None):
        result = {"status": "rolled-back", "root": str(self.root.resolve()),
                  "recovery_required": False, "original_error": str(original_error),
                  "restored": [], "unrestored": [], "preserved": [], "failures": [],
                  "snapshot": str(self.backup),
                  "secondary_errors": [str(secondary_error)] if secondary_error is not None else []}
        # 缺失的原目录先建；其余按深度回退，新目录最后 rmdir，绝不递归删除并发文件。
        def restore_order(path):
            previous = self.before[path]
            if previous is not None and previous[0] == "dir":
                return (0, len(path.parts))
            return (2 if previous is None else 1, -len(path.parts))

        order = sorted(self.after, key=restore_order)
        for relative in order:
            target, before, after = self.root / relative, self.before[relative], self.after[relative]
            label = relative.as_posix()
            try:
                current = self.state(target)
                if current == before:
                    continue
                if current != after:
                    raise RuntimeError("事务写入后发生并发修改，保留当前内容")
                if before is None:
                    if current is not None and current[0] == "dir":
                        try:
                            target.rmdir()
                        except OSError as exc:
                            if exc.errno not in (errno.ENOTEMPTY, errno.EEXIST):
                                raise
                            result["preserved"].append(label)
                            continue
                    elif current is not None:
                        target.unlink()
                elif before[0] == "dir":
                    target.mkdir(parents=True, exist_ok=True)
                    if stat.S_IMODE(target.stat().st_mode) != before[1]:
                        target.chmod(before[1])
                else:
                    _restore_native_snapshot(self.backup / relative, target)
                result["restored"].append(label)
            except Exception as exc:
                result["unrestored"].append(label)
                result["failures"].append({"path": label, "error": str(exc)})
        if result["failures"]:
            result["status"] = "rollback-incomplete"
            result["recovery_required"] = True
            result["entries"] = [{"path": p.as_posix(), "before": self.before[p], "after": self.after[p]}
                                 for p in self.after]
            try:
                pending = self.backup / "recovery.json.tmp"
                pending.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                os.replace(pending, self.backup / "recovery.json")
            except OSError as exc:
                result["failures"].append({"path": "recovery.json", "error": str(exc)})
        else:
            try:
                shutil.rmtree(self.backup)
                result["snapshot"] = None
            except OSError as exc:
                result["failures"].append({"path": str(self.backup), "error": str(exc)})
        return result


def _restore_native_snapshot(original: Path, target: Path):
    """单文件恢复先写同目录临时文件，再替换；失败不预删目标。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".aidp-restore-", dir=target.parent)
    os.close(fd)
    staged = Path(name)
    try:
        if original.is_symlink():
            staged.unlink()
            staged.symlink_to(os.readlink(original))
        else:
            shutil.copy2(original, staged)
        os.replace(staged, target)
    finally:
        if os.path.lexists(staged):
            staged.unlink()


def _expect_agent_adapter_writes(journal: _NativeInstallJournal, root: Path, agents: list):
    home = runtime_home_for(agents)
    cmd = [sys.executable, str(root / home / "scripts/agent_sync.py"), "--root", str(root),
           "--agents", ",".join(agents), "--mode", "copy", "--check"]
    process = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                             env=_native_child_env(), **L.TEXT_IO)
    try:
        planned = json.loads(process.stdout.strip().splitlines()[-1])
    except (IndexError, ValueError) as exc:
        raise RuntimeError(f"Agent 入口预登记失败：{process.stderr.strip()}") from exc
    if process.returncode not in (0, 1):
        raise RuntimeError(f"Agent 入口预登记失败：{planned.get('error') or process.stderr.strip()}")
    journal.adapter_paths = set()
    destinations = []
    for action in planned.get("actions", []):
        if action.get("op") not in {"copy", "write", "remove"} or not action.get("path"):
            continue
        destination = root / action["path"]
        destinations.append(destination.relative_to(root))
        journal.capture_tree(destination)
        if action["op"] != "copy":
            continue
        source_name = action.get("from", "")
        if source_name.startswith("AIDP_HOME/"):
            family = (runtime_layout.RUNTIME_HOME["claude"] if action["path"].startswith(".claude/")
                      else runtime_layout.RUNTIME_HOME["shared"])
            source = root / family / source_name[len("AIDP_HOME/"):]
        else:
            source = Path(source_name)
            if not source.is_absolute():
                source = root / source
        if source.is_dir() and not source.is_symlink():
            journal.expect_tree(destination, source, include=lambda path:
                                "__pycache__" not in path.parts and path.suffix != ".pyc")
            journal.expect(destination / agent_adapter.GENERATED_FILE)
    journal.adapter_paths = {p for p in journal.before for destination in destinations
                             if p == destination or destination in p.parents or p in destination.parents}


def _recovery_prefix(root: Path) -> str:
    identity = L.sha256(os.fsencode(root.resolve()))[:16]
    return f"aidp-native-recovery-{identity}-"


def native_recovery_evidence(root: Path) -> list:
    """只读查询本项目未恢复项；按写前指纹验证手工恢复，不要求删除快照。"""
    root = Path(root).resolve()
    evidence = []
    for directory in root.parent.glob(_recovery_prefix(root) + "*"):
        manifest = directory / "recovery.json"
        try:
            value = json.loads(manifest.read_text(encoding="utf-8"))
            if not isinstance(value, dict) or value.get("root") != str(root):
                raise ValueError("恢复清单项目标识不匹配")
            if not value.get("recovery_required"):
                continue
            if value.get("status") != "rollback-incomplete":
                evidence.append({**value, "manifest": str(manifest)})
                continue
            originals = {entry["path"]: entry["before"] for entry in value.get("entries", [])}
            unresolved = []
            for relative in value["unrestored"]:
                path = Path(relative)
                if path.is_absolute() or ".." in path.parts:
                    raise ValueError("恢复路径越出项目")
                current = _NativeInstallJournal.state(root / path)
                if relative not in originals or (list(current) if current is not None else None) != originals[relative]:
                    unresolved.append(relative)
            if unresolved:
                evidence.append({**value, "manifest": str(manifest), "unrestored": unresolved})
        except FileNotFoundError:
            # 尚在执行的事务还没有失败清单。
            continue
        except (OSError, ValueError, KeyError, TypeError) as exc:
            evidence.append({"manifest": str(manifest), "root": str(root),
                             "status": "recovery-evidence-unreadable", "recovery_required": True,
                             "unrestored": [], "error": str(exc)})
    return evidence


def _check_memory_bodies(root: Path):
    """读取现有记忆正文（不可读文件拒绝覆盖）。

    记忆文件形态已统一：两份不同正文并存不再拒绝，由 `sync_memory_file` 以 AIDP 形态那份为主、
    另一份非重复内容并入「项目自定义」段（覆盖前备份）。
    """
    try:
        return agent_adapter.memory_bodies(root)
    except SystemExit as exc:
        raise ValueError(str(exc)) from exc


def _run_native(root: Path, a, mode: str, agents: list, agent_source: str,
                migrate_legacy: bool = False) -> dict:
    recovery = native_recovery_evidence(root)
    if recovery:
        return {"status": "blocked", "reason": "recovery-required", "recovery_required": True,
                "recovery": recovery}
    _native_namespaces(root, agents)
    if migrate_legacy and os.path.lexists(root / MIGRATION_FAILURE_LEDGER) \
            and migration_failure_evidence(root) is None:
        raise ValueError(f"迁移失败台账含用户内容或证据无效，拒绝覆盖：{root / MIGRATION_FAILURE_LEDGER}")
    version = a.version or guess_version(root) or "V0.1.0"
    user = a.user or vcs.developer_identity(root)
    _preflight_native_project_paths(root, version, user)
    _check_memory_bodies(root)
    source = _runtime_source()
    _preflight_native_entries(root, agents, source)
    _preflight_native_adapter(root, agents, source)
    managed = {".aidp", MIGRATION_FAILURE_LEDGER, ".claude", ".agents", ".codex", ".dsh", "docs", "memory",
               "env", "README.md", "AGENTS.md", "CLAUDE.md", ".gitignore",
               L.USER_FILLABLE_BASELINE, L.REWRITE_QUEUE_FILE}
    managed.update(Path(rel).parts[0] for rel in L.skeleton_dirs(root, version, user)
                   if rel and not rel.startswith(".aidp/"))
    journal = _NativeInstallJournal(root, managed)
    token = L.FILE_MUTATION.set(journal.mutation)
    try:
        result = _run_native_impl(root, a, mode, agents, agent_source, journal,
                                  migrate_legacy=migrate_legacy)
        if journal.observation_errors:
            raise RuntimeError("安装写入后无法确认状态：" + str(journal.observation_errors))
    except BaseException as failure:
        L.FILE_MUTATION.reset(token)
        exc = journal.replace_error if journal.replace_error is not None else failure
        recovery = journal.rollback(exc, failure if failure is not exc else None)
        exc.rollback = recovery
        if (migrate_legacy and journal.migration_evidence is not None
                and not isinstance(exc, LegacyChangedDuringMigration)
                and isinstance(exc, Exception)):
            evidence = journal.migration_evidence
            try:
                if _legacy_state_digest(root / LEGACY_AIDP_DIR) == evidence["legacy_digest"]:
                    _write_migration_failure(root, evidence, journal.migration_stage, exc)
            except Exception as ledger_error:
                recovery["failures"].append({"path": MIGRATION_FAILURE_LEDGER,
                                             "error": str(ledger_error)})
        if exc is not failure:
            raise exc from failure
        raise
    else:
        L.FILE_MUTATION.reset(token)
        shutil.rmtree(journal.backup)
        # 只在安装事务成功后清理历史备份；阻断/版本保护/失败路径均不触碰恢复材料。
        if result.get("status") != "blocked" and result.get("contract_decision") in ("fill", "overwrite"):
            protected = {result["backup"]} if result.get("backup") else set()
            try:
                pruned = L.prune_backups(root, getattr(a, "keep_backups", L.PRUNE_KEEP_LAST_DEFAULT),
                                         getattr(a, "keep_days", L.PRUNE_KEEP_DAYS_DEFAULT), protected=protected)
            except OSError as exc:
                result.setdefault("warnings", []).append(f"安装已完成，历史备份清理未完成：{exc}")
            else:
                result.setdefault("actions", []).extend(
                    {"op": "prune", "path": name, "why": "成功安装后按备份保留策略清理"}
                    for name in pruned["removed"])
                if pruned["failed"]:
                    result.setdefault("warnings", []).append("历史备份清理失败，请人工核对残留：" + "、".join(pruned["failed"]))
        return result


def diagnose_notify_config(root: Path, home: str, rep: Report) -> dict:
    """升级只做本地字段/可执行条件诊断，不发送消息或猜测私有目标。"""
    script = root / home / "scripts/notify.py"
    try:
        proc = subprocess.run([sys.executable, str(script), "--repo-root", str(root), "--check-config", "--json"],
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20,
                              env=_native_child_env(), **L.TEXT_IO)
        value = json.loads(proc.stdout)
        if proc.returncode not in (0, 3) or not isinstance(value, dict) or "ready" not in value:
            raise ValueError("通知诊断未返回可用结构")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        rep.warn(f"通知配置诊断未完成：{exc}；请运行 notify.py --check-config --json")
        return {"ready": False, "status": "unavailable", "delivery_verified": False}
    if value["ready"]:
        rep.note("通知本地配置条件通过；未发送探测，目标/鉴权/送达仍未验证")
    elif value.get("reason") in ("notify.enabled=false", "notify.channels 未配置"):
        rep.note("通知已禁用或未配置；未发送探测，可用 notify.py --check-config --json 诊断")
    else:
        rep.warn("通知渠道配置不可用；" + str(value.get("repair") or "运行 notify.py --check-config --json 查看缺失字段"))
    return value


def _run_native_impl(root: Path, a, mode: str, agents: list, agent_source: str,
                     journal: _NativeInstallJournal, migrate_legacy: bool = False) -> dict:
    rep = Report(journal)
    source = _runtime_source()
    legacy = root / ".aidp"
    if legacy.is_symlink():
        if legacy.exists():
            raise ValueError(f"旧运行目录是 symlink，拒绝跟随：{legacy}")
        with L.file_mutation(legacy):
            legacy.unlink()
        rep.act("remove", ".aidp", "清理悬空旧链接")
    version = a.version or guess_version(root) or "V0.1.0"
    user = a.user or vcs.developer_identity(root)
    cfg = read_project_cfg(root)
    project = cfg.get("name") or root.name
    ctx = {"project": project, "project_cn": a.name_cn or cfg.get("name_cn") or project,
           "user": user, "version": version, "date": datetime.now().strftime("%Y-%m-%d")}
    scaffold_raw = L.bundle_version()
    previous = scaffold_marker.read_version(root)
    decision = gate_decision(previous, scaffold_raw, scaffold_marker.read_pending(root),
                             bool(L.queue_entries(root)), a.force)
    if decision == "protect":
        rep.warn("项目脚手架版本高于当前脚手架包，保留原运行包和 Agent 入口")
        preference_backup = Backup(root, rep)
        save_branch_policy(root, getattr(a, "branch_policy", None), rep, preference_backup)
        save_visibility(root, getattr(a, "visibility", None), rep, preference_backup)
        dsh_extensions = install_dsh_command_plugin(mode, agents, rep)
        return {"mode": mode, "project": project, "version": version, "user": user,
                "vcs_mode": vcs.detect_mode(root), "dsh_extensions": dsh_extensions,
                "agents": agents, "agent_source": agent_source, "adapter_mode": "copy",
                "scaffold_version": scaffold_raw, "previous_scaffold_version": previous,
                "contract_decision": decision, "pending": False, "rewrite_queue": [],
                "orphans": rep.orphans, "removed_contracts": rep.removed_contracts,
            "removed_modified": rep.removed_modified,
            "unregistered_gated_additions": rep.unregistered_gated_additions, "local_overwritten": rep.local_overwritten,
                "backup": preference_backup.dir.name if preference_backup.dir else None,
                "actions": rep.actions, "warnings": rep.warnings, "notes": rep.notes}
    if migrate_legacy and a.no_agent_sync:
        rep.warn("旧运行目录迁移需要先校验 Agent 原生命令入口，不能使用 --no-agent-sync")
        return {"status": "blocked", "reason": "agent-sync-disabled",
                "mode": mode, "project": project, "version": version, "user": user,
                "vcs_mode": vcs.detect_mode(root), "dsh_extensions": None,
                "agents": agents, "agent_source": agent_source, "adapter_mode": "copy",
                "scaffold_version": scaffold_raw, "previous_scaffold_version": previous,
                "contract_decision": decision, "pending": False, "rewrite_queue": [],
                "orphans": rep.orphans, "removed_contracts": rep.removed_contracts,
            "removed_modified": rep.removed_modified,
            "unregistered_gated_additions": rep.unregistered_gated_additions, "local_overwritten": rep.local_overwritten, "backup": None,
                "actions": rep.actions, "warnings": rep.warnings, "notes": rep.notes}
    # 运行包替换也会搬走其内的已安装 SKILL；不能到 sync_config/self-install 时再取旧模板。
    config_template_before = snapshot_config_template(root)
    bk = Backup(root, rep)
    legacy_backup_files = []
    if migrate_legacy:
        try:
            original = _complete_tree_state(legacy)
            saved = bk.save_tree(LEGACY_AIDP_DIR)
            if saved is None or _complete_tree_state(saved) != original \
                    or _complete_tree_state(legacy) != original:
                raise RuntimeError("旧运行目录完整备份校验失败")
            legacy_backup_files = _legacy_backup_files(root, legacy, saved, rep)
            journal.migration_evidence = {
                "backup_path": saved.relative_to(root).as_posix(),
                "legacy_digest": _legacy_state_digest(legacy),
                "backup_digest": _legacy_state_digest(saved),
            }
        except (OSError, RuntimeError) as exc:
            rep.warn(f"旧运行目录备份失败，已保留原目录：{exc}")
            return {"status": "blocked", "reason": "legacy-backup-failed",
                    "mode": mode, "project": project, "version": version, "user": user,
                    "vcs_mode": vcs.detect_mode(root), "dsh_extensions": None,
                    "agents": agents, "agent_source": agent_source, "adapter_mode": "copy",
                    "scaffold_version": scaffold_raw, "previous_scaffold_version": previous,
                    "contract_decision": decision, "pending": False, "rewrite_queue": [],
                    "orphans": rep.orphans, "removed_contracts": rep.removed_contracts,
            "removed_modified": rep.removed_modified,
            "unregistered_gated_additions": rep.unregistered_gated_additions, "local_overwritten": rep.local_overwritten, "backup": bk.dir.name if bk.dir else None,
                    "actions": rep.actions, "warnings": rep.warnings, "notes": rep.notes}
    specs = []
    if "claude" in agents:
        specs.append(("claude", runtime_layout.RUNTIME_HOME["claude"]))
    if {"codex", "dsh"} & set(agents):
        specs.append(("shared", runtime_layout.RUNTIME_HOME["shared"]))
    overlay_updates = set()
    # ⛔ 判据是「受管 manifest 在不在」，不是「目录在不在」：运行根降层后就是 `.claude` /
    #    `.agents` 本身，而它们作为 Agent 标记目录**空着也存在**，按目录判会去读不存在的 manifest。
    def _installed(home: str) -> bool:
        return (root / home / runtime_layout.RUNTIME_MANIFEST).is_file()

    if len(specs) == 2 and all(_installed(home) for _kind, home in specs):
        overlays = {home: runtime_layout._user_overlay(root / home, home, kind)
                    for kind, home in specs}
        first, second = (home for _kind, home in specs)
        for relative in overlays[first].keys() & overlays[second].keys():
            if overlays[first][relative] != overlays[second][relative]:
                raise RuntimeError(f"双包用户文件冲突: {relative}")
        if overlays[first] != overlays[second]:
            overlay_updates.update((first, second))
    journal.migration_stage = "render-runtime"
    # ⛔ 快照必须在安装前取：`templates/` 是受管契约，安装后模板位已是新版、再比就分不出
    #    「用户改过」与「版本升级」。
    main_memory_before = _prev_delivered(root, L.MEMORY_TPL_REL)
    optional_rules_before = snapshot_optional_rules(root, [home for _kind, home in specs])
    fillable_before = snapshot_runtime_fillable(root)
    fillable_homes = []
    for kind, home in specs:
        dest = root / home
        preserve_gated = False
        manifest = None
        if _installed(home):
            current = dest / runtime_layout.RUNTIME_MANIFEST
            manifest = json.loads(current.read_text(encoding="utf-8"))
            preserve_gated = decision == "fill" and manifest.get("version") == scaffold_raw and not a.force
            if preserve_gated:
                _added = _unregistered_gated_additions(source, dest, manifest)
                if _added:
                    for _r in _added:
                        if _r not in rep.unregistered_gated_additions:
                            rep.unregistered_gated_additions.append(_r)
                    rep.warn(f"{home}：同版本升级不新增门控契约，脚手架已有 {len(_added)} 个新增契约文件未下发"
                             f"（{', '.join(_added[:5])}{' …' if len(_added) > 5 else ''}），"
                             "scripts/ 已按字节覆盖，运行包处于新旧混合态；"
                             f"整体对齐请加 --force 重跑 upgrade（先整包备份再覆盖，本地改动见 local_overwritten）")
            if preserve_gated:
                # D-02：同版本 fill 保留门控契约、却按字节覆盖 scripts/ → 两者可能新旧混装，必须明说。
                _gated_diff = _gated_stale(source, dest, home)
                if _gated_diff and _ungated_stale(source, dest, home):
                    rep.warn(f"{home}：同版本升级不覆盖门控契约，但 scripts/ 将按字节覆盖；"
                             f"{len(_gated_diff)} 个契约文件与 bundle 不同（旧版或本地改动，"
                             f"{', '.join(_gated_diff[:5])}{' …' if len(_gated_diff) > 5 else ''}），"
                             "脚本与流程文本可能不匹配；整体对齐请加 --force 重跑 upgrade"
                             "（先整包备份再覆盖，本地改动见 local_overwritten）")
            if preserve_gated and home not in overlay_updates:
                try:
                    runtime_layout.validate_runtime(dest, expected_home=home)
                except ValueError:
                    pass  # 受管文件漂移由 render_runtime 完整备份后修复。
                else:
                    # ★ `scripts/` 不受版本门控（`L.UNGATED_DIRS`）：同版本下 bundle 脚本修了 bug，
                    #   下游也必须拿到——只看「已装 == 已装 manifest」会整包跳过，修复永远到不了下游。
                    stale = _ungated_stale(source, dest, home)
                    if not stale:
                        continue
                    rep.note(f"{home}：同版本下 {len(stale)} 个脚本与 bundle 不同，按字节覆盖下发"
                             f"（{', '.join(stale[:5])}{' …' if len(stale) > 5 else ''}）")
        def backup_runtime(_destination, runtime_home=home):
            saved = bk.save_tree(runtime_home)
            if saved is not None:
                rep.note(f"运行包替换前完整备份：{saved.relative_to(root).as_posix()}")
            return saved

        # ★ 在**整包替换之前**算出「本地改过、且新版也改了 → 即将被覆盖」的契约清单。
        #   判据 = 上一版安装时记下的指纹（`installed_manifest`）对手工改过的文件不再成立，
        #   且该文件在本次新包里确实有对应物（否则它是 orphans，不是被覆盖）。
        #   ⛔ 不在这时算就永远算不出来：替换之后旧字节已被备份目录接管，而输出里一个空
        #   `local_overwritten` 与「用户确实没改过」在 JSON 上完全同形。
        _prev_manifest = ({name: meta["sha256"] for name, meta in manifest["files"].items()}
                          if manifest is not None else installed_manifest(root))
        _source_rels = _source_runtime_rels(source)
        if isinstance(_prev_manifest, dict):
            for _rel, _sha in sorted(_prev_manifest.items()):
                if _rel in L.USER_FILLABLE_CONTRACTS:
                    continue  # overlay 保留用户内容，不属于被覆盖的契约。
                if preserve_gated and Path(_rel).parts[0] not in L.UNGATED_DIRS:
                    continue
                _live = dest / _rel
                if not _live.is_file() or _live.is_symlink():
                    continue
                if _rel not in _source_rels:
                    continue          # 新版已无此契约 → 属 orphans 范畴
                try:
                    _now = L.sha256(_live.read_bytes())
                except OSError:
                    continue
                if _now != _sha:
                    rep.note_overwrite(_rel)

        # ★ 旧 manifest 管理、新 source 已撤掉的文件必须在替换前记录；
        #   同版本也会删除退休 scripts，但仍保留门控契约和 user_files。
        if isinstance(_prev_manifest, dict):
            _new_src = _source_rels
            _user_owned = set(manifest.get("user_files", [])) if manifest is not None else set()
            for _rel in sorted(set(_prev_manifest) - _new_src - _user_owned):
                if preserve_gated and Path(_rel).parts[0] not in L.UNGATED_DIRS:
                    continue
                _live = dest / _rel
                if not _live.is_file() or _live.is_symlink() or runtime_layout._adapter_generated(dest, _rel):
                    continue
                try:
                    _changed = L.sha256(_live.read_bytes()) != _prev_manifest[_rel]
                except OSError:
                    continue
                _bucket = rep.removed_modified if _changed else rep.removed_contracts
                if _rel not in _bucket:
                    _bucket.append(_rel)

        for directory in (dest, *(dest / name for name in runtime_layout.RUNTIME_DIRS)):
            if not directory.exists():
                journal.expect(directory)
        runtime_layout.render_runtime(source, dest, home, scaffold_raw, kind,
                                      backup_callback=backup_runtime, preserve_gated=preserve_gated,
                                      replace_func=journal.replace)
        rep.act("install", home + "/", "Agent 原生运行包")
        if not preserve_gated:
            fillable_homes.append(home)
        # ★ 孤儿契约：上一版受管清单里有、当前脚手架已不提供 —— 只报告不删除。
        #   漏报的后果是项目里留着一份「看着生效、实际早已无调用方」的契约，
        #   而它与「本项目特化了这一条」在磁盘上完全同形，只有对照旧 manifest 才分得清。
        if isinstance(_prev_manifest, dict):
            _new_rels = _source_rels
            for _rel in sorted(set(_prev_manifest) - _new_rels):
                if not (dest / _rel).exists():
                    continue          # 已被用户删掉，不算孤儿
                if _rel not in rep.orphans:
                    rep.orphans.append(_rel)
    # 可选规则的安装位不在下发面里（真源没有它、运行包当用户文件原样带走），
    # 不专门刷新就永久停在安装那天的版本。规则与清单必须同成同败，写入失败由外层事务回滚。
    refresh_optional_rules(root, [home for _kind, home in specs], optional_rules_before, rep)
    for ag in agents:
        marker = root / MARKER_DIRS[ag]
        if not marker.is_dir():
            _mkdir(marker, parents=True)
            rep.act("create", MARKER_DIRS[ag] + "/", "Agent 标记目录")
    dirs = [d for d in L.skeleton_dirs(root, version, user) if not d.startswith(".aidp/")]
    for rel in dirs:
        _mkdir(root / rel, parents=True, exist_ok=True)
    sync_docs(root, bool(previous), rep, bk, agents)
    sync_config(root, ctx, rep, bk, agents, branch_policy=getattr(a, "branch_policy", None),
                previous_template=config_template_before, project_version=previous,
                visibility=getattr(a, "visibility", None))
    sync_memory(root, ctx, bool(previous), rep, bk, agents)
    sync_root_files(root, ctx, agents, rep, bk)
    if decision != "protect":
        sync_memory_file(root, agents, ctx, decision, bool(previous), rep, bk,
                         previous_template=main_memory_before)
    _install_native_skill(root, agents, rep, bk)
    sync_runtime_fillable(root, fillable_homes, fillable_before, rep)
    manage_gitkeep(root, dirs, rep)
    ensure_nav_readmes(root, rep)
    manage_gitkeep(root, dirs, rep)
    queue = L.queue_entries(root)
    if scaffold_raw and decision != "protect":
        with L.file_mutation(root / scaffold_marker.CONFIG_REL):
            if queue:
                scaffold_marker.write_pending(root, scaffold_raw)
            else:
                scaffold_marker.write_version(root, scaffold_raw)
    dsh_extensions = install_dsh_command_plugin(mode, agents, rep)
    if not a.no_agent_sync:
        journal.migration_stage = "agent-adapters"
        _expect_agent_adapter_writes(journal, root, agents)
        run_agent_sync(root, agents, "copy", rep, strict=True)
    active_homes = {home for _kind, home in specs}
    for home in sorted(set(runtime_layout.RUNTIME_HOME.values()) - active_homes):
        destination = root / home
        if not os.path.lexists(destination):
            continue
        runtime_layout._assert_contained(destination, root)
        if not destination.is_dir():
            raise ValueError(f"未受管运行目录不能清理：{destination}")
        manifest_path = destination / runtime_layout.RUNTIME_MANIFEST
        runtime_layout._assert_contained(manifest_path, root)
        if not manifest_path.exists():
            continue  # 保留下来的 Agent 配置 / 用户目录，不是仍启用的运行包。
        if runtime_layout._runtime_modified(destination):
            old_state = _complete_tree_state(destination)
            saved = bk.save_tree(home)
            if saved is None or _complete_tree_state(saved) != old_state:
                raise RuntimeError(f"不再启用的运行包备份失败：{destination}")
        removed_manifest = runtime_layout._read_manifest(destination)
        retained = runtime_layout._manifest_user_files(removed_manifest)
        removal_paths = [destination / runtime_layout.RUNTIME_MANIFEST]
        for relative, metadata in removed_manifest["files"].items():
            path = destination / relative
            if relative in retained or (relative in L.USER_FILLABLE_CONTRACTS
                                        and path.is_file()
                                        and runtime_layout._file_metadata(path) != metadata):
                continue
            removal_paths.append(path)
            if path.suffix == ".py":
                removal_paths.extend(path.parent.glob(f"__pycache__/{path.stem}.*.pyc"))
        removal_paths.extend(path for _relative, path in runtime_layout.owned_entries(destination)
                             if path.is_dir() and (path / runtime_layout.ADAPTER_MARKER).is_file())
        affected = set()
        for path in removal_paths:
            runtime_layout._assert_contained(path, destination)
            journal.capture_tree(path)
            relative = path.relative_to(root)
            affected.update(p for p in journal.before if p == relative or relative in p.parents)
            for parent in path.parents:
                if parent == destination:
                    break
                journal.expect(parent)
                affected.add(parent.relative_to(root))
        try:
            runtime_layout.remove_runtime(destination, home)
        finally:
            journal.finish(affected)
        rep.act("remove", home + "/", "移除停用 Agent 的受管运行包，保留用户内容")
    for agent in KNOWN_AGENTS:
        marker_dir = root / MARKER_DIRS[agent]
        if not marker_dir.is_dir():
            continue
        disabled = marker_dir / DISABLED_AGENT_MARK
        if os.path.lexists(disabled) and (disabled.is_symlink() or not disabled.is_file()
                                           or disabled.read_text(encoding="utf-8") != "disabled\n"):
            raise ValueError(f"Agent 禁用标记含用户内容，拒绝修改：{disabled}")
        if agent in agents:
            if disabled.is_file():
                with L.file_mutation(disabled):
                    disabled.unlink()
                rep.act("remove", rel_of(root, disabled), "Agent 重新启用")
        elif not disabled.is_file():
            L.write_text_lf(disabled, "disabled\n")
            rep.act("create", rel_of(root, disabled), "Agent 已切换为停用")
    for agent, rel in (("claude", ".claude/skills"), ("shared", ".agents/skills")):
        enabled = ("claude" in agents if agent == "claude" else bool({"codex", "dsh"} & set(agents)))
        if enabled:
            continue
        target = root / rel / L.SKILL_NAME
        if not os.path.lexists(target):
            continue
        runtime_layout._assert_contained(target, root)
        marker = runtime_layout._assert_contained(target / ".aidp-scaffold-generated", root)
        if not marker.is_file():
            continue  # 同名用户 SKILL 没有生成标记，不属于可清理范围。
        old_state = _complete_tree_state(target)
        saved = bk.save_tree(f"{rel}/{L.SKILL_NAME}")
        if saved is None or _complete_tree_state(saved) != old_state:
            raise RuntimeError(f"脚手架 SKILL 清理前备份失败：{target}")
        journal.remove(target, shutil.rmtree)
        rep.act("remove", f"{rel}/{L.SKILL_NAME}/", "Agent 集合不再启用")
    for _kind, home in specs:
        runtime_layout.validate_runtime(root / home, expected_home=home)
    if not a.no_agent_sync:
        adapter_home = runtime_home_for(agents)
        check = subprocess.run(
            [sys.executable, str(root / adapter_home / "scripts/agent_sync.py"),
             "--root", str(root), "--agents", ",".join(agents), "--mode", "copy", "--check"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
            env=_native_child_env(), **L.TEXT_IO)
        if check.returncode != 0:
            raise RuntimeError(f"原生 Agent 入口校验失败：{(check.stdout or check.stderr).strip()[:300]}")
    if migrate_legacy:
        journal.migration_stage = "remove-legacy"
        if _complete_tree_state(legacy) != original:
            raise LegacyChangedDuringMigration("旧运行目录在备份后发生变化，拒绝删除并保留最新修改")
        journal.remove(legacy, shutil.rmtree)
        rep.act("remove", LEGACY_AIDP_DIR + "/", "Agent 原生运行包已校验并安装")
        record = root / MIGRATION_FAILURE_LEDGER
        if record.is_file() and not record.is_symlink():
            with L.file_mutation(record):
                record.unlink()
            rep.act("remove", MIGRATION_FAILURE_LEDGER, "旧运行目录迁移已完成")
    if a.adapter_mode == "link":
        rep.actions.append({"op": "normalized", "path": "agent-adapters", "why": "link → managed-copy",
                            "action": "normalized", "from": "link", "to": "managed-copy"})
    notify_diagnostics = diagnose_notify_config(root, runtime_home_for(agents), rep)
    return {"mode": mode, "project": project, "version": version, "user": user,
            "notify_diagnostics": notify_diagnostics,
            "vcs_mode": vcs.detect_mode(root), "dsh_extensions": dsh_extensions,
            "agents": agents, "agent_source": agent_source, "adapter_mode": "copy",
            "scaffold_version": scaffold_raw, "previous_scaffold_version": previous,
            "contract_decision": decision, "pending": bool(queue), "rewrite_queue": queue,
            "orphans": rep.orphans, "removed_contracts": rep.removed_contracts,
            "removed_modified": rep.removed_modified,
            "unregistered_gated_additions": rep.unregistered_gated_additions, "local_overwritten": rep.local_overwritten, "backup": bk.dir.name if bk.dir else None,
            "legacy_backup_files": legacy_backup_files,
            "actions": rep.actions, "warnings": rep.warnings, "notes": rep.notes}


# ── 主流程 ──────────────────────────────────────────────────────────────────
def run(root: Path, a) -> dict:
    aidp_config.validate_branch_policy(getattr(a, "branch_policy", None))
    aidp_config.read_branch_policy(root)  # 非法旧配置在任何安装写入前拒绝；未选 null 不阻断安装。
    aidp_config.validate_visibility(getattr(a, "visibility", None))
    if (root / ".aidp").is_symlink() and (root / ".aidp").exists():
        raise ValueError(f"旧运行目录是 symlink，拒绝跟随：{root / '.aidp'}")
    rep = Report()
    mode = a.mode if a.mode != "auto" else detect_mode(root)[0]
    converted = None
    if mode == "init" and not (root / ".aidp").exists() and migrate.has_code(root):
        # 显式 init 遇到已有代码的仓库：按空项目铺骨架会跳过备份与已有内容保全。
        # migrate 是其超集（先备份、保留已有 README / 记忆文件、不动代码），故转 migrate 并说明。
        mode = "migrate"
        converted = {"from": "init", "to": "migrate", "reason": "检测到已有代码"}
    agents, agent_source = resolve_agents(root, a.agent, interactive=not a.json)
    if mode in ("migrate", "upgrade") and a.agent and parse_agents(a.agent):
        agents, agent_source = parse_agents(a.agent), "argument"
    if (root / LEGACY_AIDP_DIR).is_dir():
        if mode == "init":
            raise ValueError("旧运行目录已存在，不能按 init 覆盖；请使用 migrate")
        result = _run_native(root, a, mode, agents, agent_source, migrate_legacy=True)
    else:
        result = _run_native(root, a, mode, agents, agent_source)
    if converted:
        result["mode_converted"] = converted
        result["notes"] = list(result.get("notes") or []) + [
            "显式 init 遇到已有代码的仓库（检测到已有代码），已按 migrate 处理：先备份、保全已有内容、代码一字不动；"
            "迁入 code/ 目录与路径引用同步见 SKILL.md Mode 2"]
    policy = aidp_config.branch_policy(root)
    result.update(branch_policy=policy["policy"], needs_choice=policy["needs_choice"])
    visibility = aidp_config.project_visibility(root)
    result.update(visibility=visibility["policy"], visibility_needs_choice=visibility["needs_choice"])
    if visibility["needs_choice"]:
        result["warnings"] = list(result.get("warnings") or []) + [
            "项目性质（project.visibility）尚未选择，按 public 处理（凭据一律写 `${ENV:示例值}`）。"
            "请向用户询问一次：团队内闭源（internal，凭据允许带入提交）/ 公共开源（public），"
            "再用 `scaffold.py --visibility internal|public` 或 `aidp_config.py set project.visibility …` 保存"]
    return result


def print_human(res: dict):
    if res.get("recovery_required"):
        print("[scaffold] 回退尚未完成，升级已阻断；请按恢复清单处理：")
        for record in res.get("recovery", []):
            print(f"  {record['manifest']}")
        return
    print(f"[scaffold] 模式 {res['mode']} · 项目 {res['project']} · 版本 {res['version']} · 用户 {res['user']}")
    print(f"[scaffold] Agent {','.join(res['agents'])}（来源 {res['agent_source']}）· 适配层 {res['adapter_mode']}")
    print(f"[scaffold] 脚手架 {res['previous_scaffold_version'] or '未建立'} → {res['scaffold_version']}"
          f"（契约处置：{res['contract_decision']}）")
    state = res.get("dsh_extensions")
    if state:
        # ⛔ 不得把 `cli-unavailable` / `unknown` 说成「未安装」：那是本进程的探测能力问题，不是扩展状态。
        mark = MARKS["ok"] if state in DSH_STATE_READY else MARKS["warn"]
        print(f"[scaffold] {mark} DSH 扩展 {DSH_PLUGIN_NAME}：{state}"
              f"（{DSH_STATE_LABEL.get(state, '状态未知')}）")
    counts = {}
    for x in res["actions"]:
        counts[x["op"]] = counts.get(x["op"], 0) + 1
    print("[scaffold] 动作：" + (" · ".join(f"{k} {v}" for k, v in counts.items()) or "无"))
    for x in res["actions"]:
        if x["op"] not in ("create", "update") or not x["path"].startswith(".aidp/"):
            print(f"  {x['op']:10} {x['path']}" + (f"（{x['why']}）" if x["why"] else ""))
    for w in res["warnings"]:
        print(f"  {MARKS['warn']} {w}")
    for n in res["notes"]:
        print(f"  {MARKS['info']} {n}")
    # ★ 本地改过、又被新版覆盖：必须逐项说出来。⚠️ 静默覆盖用户的改动是升级路径上
    #   最难挽回的失信 —— 而「没列」与「没改过」在输出上完全同形。
    overwritten = res.get("local_overwritten") or []
    if overwritten:
        print(f"[scaffold] {MARKS['warn']} 本地改过、已被新版覆盖 {len(overwritten)} 份"
              f"（原文件在备份 {res.get('backup') or '见 .aidp-backup-*'} 内可取回）：")
        for rel in overwritten:
            print(f"    · {rel}")
    removed = res.get("removed_contracts") or []
    removed_mod = res.get("removed_modified") or []
    if removed or removed_mod:
        print(f"[scaffold] {MARKS['warn']} 新版已不提供的旧契约 {len(removed) + len(removed_mod)} 份，覆盖升级时已随整包替换删除"
              f"（原文件在备份 {res.get('backup') or '见 .aidp-backup-*'} 内可取回）：")
        for rel in removed:
            print(f"    · {rel}")
        for rel in removed_mod:
            print(f"    · {rel}（本地改过，请核对备份中的改动是否需要迁移）")
    # 孤儿契约：项目里有、当前脚手架已没有 —— 只报告不删除。
    orphans = res.get("orphans") or []
    if orphans:
        print(f"[scaffold] {MARKS['warn']} 孤儿契约 {len(orphans)} 份（脚手架已不提供，未删除；确认后再手动删）：")
        for rel in orphans:
            print(f"    · {rel}")
    if res["pending"]:
        print(f"[scaffold] {MARKS['pending']} 语义改写待办 {len(res['rewrite_queue'])} 条（{L.REWRITE_QUEUE_FILE}）："
              "逐条语义改写后跑 finalize_upgrade.py（核验每条已改写、删除队列并收口；无需改动的条目用 --accept 标记）")
    else:
        print(f"[scaffold] {MARKS['ok']} 无语义改写待办，scaffold.version 已写入")


def main(argv=None) -> int:
    # ① 先把控制台配成不会因编码抛异常（Windows GBK 下 emoji 一 print 就 UnicodeEncodeError），
    #    ② 再按实际能力决定用 emoji 还是 ASCII 记号。⛔ 绝不能让「打印」把整次执行判死。
    global MARKS
    MARKS = L.console_marks()
    ap = argparse.ArgumentParser(description="AIDP 脚手架：init / migrate / upgrade")
    ap.add_argument("root", nargs="?", default=".")
    ap.add_argument("--detect", action="store_true", help="只探测并输出 JSON")
    ap.add_argument("--mode", choices=("auto", "init", "migrate", "upgrade"), default="auto")
    ap.add_argument("--version", default=None, help="项目业务版本号，如 V0.1.0")
    ap.add_argument("--user", default=None, help="开发者标识（缺省 git config user.name）")
    ap.add_argument("--agent", default="", help="项目根无 Agent 标记目录时装配的 Agent：claude,codex,dsh")
    ap.add_argument("--adapter-mode", choices=("link", "copy"), default="copy" if os.name == "nt" else "link")
    ap.add_argument("--name-cn", default=None, help="项目中文名（写入 memory/aidp-config.yaml）")
    ap.add_argument("--branch-policy", choices=("current", "new"), default=None,
                    help="显式保存开发分支偏好；缺省保留已有选择或 null，不创建或切换分支")
    ap.add_argument("--visibility", choices=("internal", "public"), default=None,
                    help="项目性质（写入 memory/aidp-config.yaml 的 project.visibility）：internal = 团队内闭源，凭据允许带入提交；"
                         "public = 公共开源，敏感项写 ${ENV:示例值}；缺省保留原值，未选择保持 null 并提示")
    ap.add_argument("--force", action="store_true", help="无视版本门控覆盖契约文件")
    ap.add_argument("--keep-backups", type=int, default=L.PRUNE_KEEP_LAST_DEFAULT,
                    help="备份保留个数（0 = 不清理）")
    ap.add_argument("--keep-days", type=int, default=L.PRUNE_KEEP_DAYS_DEFAULT)
    ap.add_argument("--no-agent-sync", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    root = Path(a.root).resolve()
    if not root.is_dir():
        print(f"项目根不存在：{root}", file=sys.stderr)
        return 2
    if a.detect:
        try:
            result = detect(root)
        except ValueError as exc:
            print(json.dumps({"status": "invalid", "error": str(exc)}, ensure_ascii=False))
            return 2
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if L.is_template_project(root):
        print(f"{MARKS['block']} 目标是 AIDP 模板项目自身：模板维护请用 mirror_to_bundle.py，不在模板上运行脚手架",
              file=sys.stderr)
        return 2
    if not (L.BUNDLE_AIDP.is_dir() and L.bundle_version()):
        print(f"{MARKS['block']} 脚手架 bundle 不完整（缺 assets/aidp 或 assets/SCAFFOLD_VERSION）", file=sys.stderr)
        return 2
    user = vcs.developer_identity(root, a.user)
    if not user or not L.USER_RE.match(user):
        print(f"{MARKS['block']} 开发者标识无效：{user!r}（仅字母数字 _ . -；用 --user 指定或设置 git config user.name）",
              file=sys.stderr)
        return 2
    a.user = user
    if a.version and not L.VERSION_RE.match(a.version):
        print(f"{MARKS['block']} 版本号格式应为 V0.1.0：{a.version}", file=sys.stderr)
        return 2
    try:
        res = run(root, a)
    except Exception as e:
        rollback = getattr(e, "rollback", None)
        if a.json:
            result = {"status": rollback["status"] if rollback else "failed",
                      "error_type": type(e).__name__, "error": str(e)}
            if rollback is not None:
                result.update(rollback=rollback, recovery_required=rollback["recovery_required"])
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print(f"{MARKS['block']} {e}", file=sys.stderr)
            if rollback is not None:
                print(json.dumps(rollback, ensure_ascii=False, indent=2), file=sys.stderr)
        return 2
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print_human(res)
    return 3 if res.get("status") == "blocked" else 0


if __name__ == "__main__":
    sys.exit(main())
