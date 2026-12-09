#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""scaffold_lib.py —— 脚手架各脚本共用的常量与确定性工具（仅标准库）。

被 `scaffold.py` / `migrate.py` / `verify.py` / `mirror_to_bundle.py` 共同 import，
目录清单、契约目录、忽略集、占位符渲染、gitignore 托管区、备份保留策略都只在这里定义一次。
"""
import hashlib
from contextlib import nullcontext
from contextvars import ContextVar
from difflib import SequenceMatcher
import importlib.util
import sys
import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

SKILL_NAME = "aidp-code-engineer"
SKILL_DIR = Path(__file__).resolve().parent.parent
ASSETS = SKILL_DIR / "assets"
BUNDLE_AIDP = ASSETS / "aidp"
# 模板仓库里脚手架 skill 的落点（标准 skill 仓库结构：根级 `skills/<name>/`）。
TEMPLATE_SKILL_REL = f"skills/{SKILL_NAME}"


def template_aidp():
    """脚手架 skill 就地所在的模板仓库 `.aidp/`；不在模板仓库内（下游安装位）时返回 None。

    兼容两种落点：根级 `skills/<name>/`（当前标准结构，`parents[1]` 即仓库根）与
    历史的 `.aidp/skills/<name>/`（`parents[1]` 即 `.aidp` 本身）。
    """
    for cand in (SKILL_DIR.parents[1], SKILL_DIR.parents[1] / ".aidp"):
        if cand.name == ".aidp" and (cand / "scripts/agent_sync.py").is_file():
            return cand
    return None


def template_root():
    """脚手架 skill 就地所在的模板仓库根；不在模板仓库内时返回 None。"""
    aidp = template_aidp()
    return aidp.parent if aidp else None

# ── 契约目录 ────────────────────────────────────────────────────────────────
# 受版本门控：项目版本 < 脚手架版本才整体覆盖到新版；同版本保留既有契约正文，只恢复
# 旧 manifest 已登记但被删的文件（bundle 同版本新增的门控文件不补，升级报告会列出）。
GATED_DIRS = ("agents", "commands", "rules", "flows", "reference", "hooks", "templates", "skills", "plugins")
# 不受版本门控：字节不同即覆盖。
UNGATED_DIRS = ("scripts",)
MIRROR_DIRS = ("agents", "commands", "rules", "flows", "reference", "scripts", "hooks", "templates", "plugins")
# 模板项目自有、不下发的资产（相对 `.aidp/`）：
# - `scripts/tests/`：本仓回归单测
# - `scripts/design-goals-baseline.txt`：设计目标棘轮 baseline（`设计目标.md` 本身也不下发）
# - `scripts/stale-phrases.txt`：陈旧短语黑名单数据，**内容全是本仓版本演进史**（旧目录名 / 旧
#   口径 / 旧命令写法，按版本一行条）。随 `scripts/` 下发会让下游收到模板的维护史；而下游跑
#   `check_stale_phrases` 时因根无 `版本变更历史.md` 恒 N/A（脚本在、数据不用），故数据文件不下发。
TEMPLATE_OWNED = ("scripts/tests/", "scripts/design-goals-baseline.txt", "scripts/stale-phrases.txt")
# Agent 原生运行包包含完整静态运行契约；脚手架自身与模板维护资产不递归下发。
RUNTIME_DIRS = (
    "agents", "commands", "flows", "hooks", "plugins", "reference",
    "rules", "scripts", "skills", "templates",
)
RUNTIME_EXCLUDES = (
    "skills/aidp-code-engineer/",
    "scripts/tests/",
    "scripts/design-goals-baseline.txt",
    "scripts/stale-phrases.txt",
)
# 脚手架自身安装到下游时不带的子树（相对 skill 目录）：模板回归单测、下游模板真源（下游只用派生出的 assets/）
SELF_INSTALL_EXCLUDE = ("scripts/tests/", "sources/")
def is_template_owned(rel_to_aidp: str) -> bool:
    return any(rel_to_aidp == x or (x.endswith("/") and rel_to_aidp.startswith(x)) for x in TEMPLATE_OWNED)


# 用户填充型契约：脚手架发骨架、项目持续填写；填过的不覆盖，改入语义改写队列。
USER_FILLABLE_CONTRACTS = {"reference/子Agent必读.md"}
USER_FILLABLE_BASELINE = ".aidp-user-fillable.json"
# 按需安装的可选规则：(模板位, 安装位)，均相对**运行根**（`.claude/` 或 `.agents/`；⛔ 不是模板的 `.aidp/`）。
OPTIONAL_RULES = (("templates/optional-rules/webmcp.md", "rules/webmcp.md"),
                  ("templates/optional-rules/client-mcp.md", "rules/client-mcp.md"))
OPTIONAL_INSTALLED_CONTRACTS = {inst for _, inst in OPTIONAL_RULES}

REWRITE_QUEUE_FILE = ".aidp-rewrite-queue.txt"
MANIFEST_REL = "assets/CONTRACT_MANIFEST.json"
MEMORY_TPL_REL = "assets/AGENTS.md.tpl"
PARADIGM_MEMORY_REL = ".aidp/AIDP-AGENTS.md"   # 模板仓库的下发记忆源（仅模板仓库有；不镜像、经 sync_memory_md.py 生成模板）
CONFIG_TPL_REL = "assets/aidp-config.yaml.tpl"

# 升级时「键仍在、含义变了」的配置：不改下游的值，只在升级报告里告知旧值现在如何被解释。
# （键被删除的退休键由 scaffold._retire_config_keys 按旧/新模板差集清理，不在此表。）
# 每项：(键路径, 起始版本, 说明)。新增语义变化时只需往这里加一行。
CONFIG_KEY_REINTERPRETED = (
    (("execution_policy", "execution_budget", "agents"), "V1.2.5",
     "agents 由「累计启动数」改为「同时运行的上限」（并发硬限，满额排队）；原值现按并发上限解释，累计启动数只作统计"),
    (("execution_policy", "execution_budget", "processes"), "V1.2.5",
     "processes 由「累计启动数」改为「同时运行的上限」（并发硬限）；原值现按并发上限解释，0 表示明确禁止启动"),
    (("execution_policy", "execution_budget", "scanned_files"), "V1.2.5",
     "scanned_files 默认改为总量软限（只预警）；你显式写入的值继续按硬上限生效，不会被放宽"),
    (("execution_policy", "execution_budget", "elapsed_seconds"), "V1.2.5",
     "elapsed_seconds 默认改为总量软限（只预警）；你显式写入的值继续按硬上限生效，不会被放宽"),
    (("cicd", "auto_trigger"), "V1.2.0",
     "auto_trigger 是兼容旧键：单独设置不再改变行为，只有同时存在 auto_trigger_source 才拦截自动触发"),
)

def config_note_applies(project_version, since) -> bool:
    """语义变化提示只对「从低于起始版本升上来」的项目出示一次；项目原版本未知时保守出示。"""
    previous, start = parse_ver(project_version), parse_ver(since)
    return previous is None or start is None or previous < start


# 人工关闭护栏的逃生文件：升级后仍会静默生效，升级报告须点名（不自动删除）。
GUARD_OFF_FILES = ("memory/.pretool-guard-off", "memory/.entry-guard-off", "memory/.test-guard-off",
                   "memory/.autopilot-stop-guard-off")
GUARD_OFF_CONFIG_KEYS = (("entry_guard", "enabled"), ("test_guard", "enabled"), ("stop_guard", "enabled"))
VERSION_REL = "assets/SCAFFOLD_VERSION"
CHANGELOG = "版本变更历史.md"

# 项目级 memory 模板（create-if-missing，绝不覆盖真实内容）
MEMORY_TEMPLATES = (
    ("projectBrief.md.tpl", "memory/projectBrief.md"),
    ("productContext.md.tpl", "memory/productContext.md"),
    ("systemPatterns.md.tpl", "memory/systemPatterns.md"),
    ("techContext.md.tpl", "memory/techContext.md"),
    ("databaseBaseline.md.tpl", "memory/databaseBaseline.md"),
)
ARCH_DOCS = ("架构约束.md", "技术选型.md", "UI规范约束.md")

# ── 忽略集（镜像、下发、指纹统一口径）────────────────────────────────────────
IGNORE_DIRS = {"__pycache__", ".git", ".pytest_cache", "node_modules"}
IGNORE_SUFFIX = {".pyc", ".pyo"}
IGNORE_FILES = {".DS_Store", "Thumbs.db", "config.json", ".env"}
_CRED_RE = re.compile(r"^auth\..+\.json$")


def is_ignored(rel_parts) -> bool:
    parts = list(rel_parts)
    if any(p in IGNORE_DIRS for p in parts):
        return True
    name = parts[-1] if parts else ""
    return (name in IGNORE_FILES or Path(name).suffix in IGNORE_SUFFIX
            or bool(_CRED_RE.match(name)))


def iter_files(base: Path):
    """base 下全部文件（排序、按忽略集过滤），yield (相对 posix 路径, Path)。"""
    if not base.is_dir():
        return
    for p in sorted(base.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(base)
        if is_ignored(rel.parts):
            continue
        yield rel.as_posix(), p


# -- bundle 内的「遮名」文件 ----------------------------------------------
# 脚手架自带的契约 bundle 里有 13 份 SKILL.md（7 个下发 SKILL + 6 个插件内嵌 SKILL）。
# 有的 Agent 会递归发现 SKILL.md —— 于是脚手架**还没初始化**，它旗下的 skill 就先被注册了。
# 故 bundle 内一律存为 `SKILL.md.in`，读出 / 安装时还原；安装结果与遮名前逐字节一致。
BUNDLE_MASK_SUFFIX = ".in"
BUNDLE_MASKED_NAMES = ("SKILL.md",)


def bundle_mask(rel: str) -> str:
    """安装路径 → bundle 内存放路径。"""
    return rel + BUNDLE_MASK_SUFFIX if rel.rpartition("/")[2] in BUNDLE_MASKED_NAMES else rel


def bundle_unmask(rel: str) -> str:
    """bundle 内存放路径 → 安装路径。

    ⛔ 调用方**无条件**调它、不要按来源分支：真实的 `.aidp/` 树里永远不会出现 `SKILL.md.in`，
    对它是空操作。按来源判断则每新增一个读 bundle 的地方都得记得判一次，必漏。
    """
    if rel.endswith(BUNDLE_MASK_SUFFIX):
        base = rel[: -len(BUNDLE_MASK_SUFFIX)]
        if base.rpartition("/")[2] in BUNDLE_MASKED_NAMES:
            return base
    return rel


def iter_bundle_files(base: Path):
    """同 `iter_files`，但把 bundle 遮名还原成安装名。读 bundle 一律走这个。"""
    for rel, p in iter_files(base):
        yield bundle_unmask(rel), p


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ── 确定性写入与控制台 ──────────────────────────────────────────────────────
# 安装事务按实际写入口取快照；其他脚本无需知道事务，也不改变 pathlib 全局行为。
FILE_MUTATION = ContextVar("scaffold_file_mutation", default=None)


def file_mutation(path: Path):
    observer = FILE_MUTATION.get()
    return observer(Path(path)) if observer is not None else nullcontext()


def write_text_lf(path: Path, text: str) -> None:
    r"""确定性写文本：恒为 UTF-8 + LF。

    ⛔ 不得退回 `Path.write_text(..., encoding="utf-8")`：Windows 上文本模式把每个 `\n` 翻成
    `\r\n`，写出的字节与 LF 真源逐字不等 —— 运行包 manifest、bundle 比对、agent_sync 漂移
    检测都会整片假红（一个 262 行的 flow 分片会凭空胖 262 字节，还能顶穿分片体积上限）。
    """
    with file_mutation(path):
        Path(path).write_bytes(text.encode("utf-8"))


_CONSOLE_MARKS = {"ok": "✅", "error": "❌", "warn": "⚠️", "info": "ℹ️",
                  "done": "🎉", "pending": "⏳", "block": "⛔"}
_CONSOLE_ASCII = {"ok": "[OK]", "error": "[X]", "warn": "[!]", "info": "[i]",
                  "done": "[DONE]", "pending": "[..]", "block": "[STOP]"}


def _stream_can_encode(stream, probe: str) -> bool:
    encoding = getattr(stream, "encoding", None)
    if not encoding:
        return False
    try:
        probe.encode(encoding)
    except (UnicodeEncodeError, LookupError, TypeError):
        return False
    return True


class _SafeConsole:
    """兜底输出代理：编码不了的字符就地替换，⛔ 不让一次 print 把整次执行判死。

    ASCII 降级只解决**状态记号**；正文里还有 `↔`、`★`、中文标点等 GBK 未必收录的字符
    （`verify.py` 的护栏标题就带 `↔`）。检查全跑完了、结论也算出来了，却死在汇报上是最坏的
    结局，所以这里按流自身的编码做一次有损重写，信息损失一个字符好过丢掉整份报告。
    """

    def __init__(self, stream, encoding: str):
        self._stream = stream
        self.encoding = encoding

    def write(self, text):
        try:
            return self._stream.write(text)
        except UnicodeEncodeError:
            safe = text.encode(self.encoding, "backslashreplace").decode(self.encoding, "replace")
            return self._stream.write(safe)

    def flush(self):
        flush = getattr(self._stream, "flush", None)
        if flush is not None:
            flush()

    def __getattr__(self, name):
        return getattr(self._stream, name)


def configure_console() -> bool:
    """把本进程 stdout/stderr 配成不会因编码而抛异常；返回是否还能打印非 ASCII 记号。

    Windows 控制台默认 GBK：`❌`/`⚠️` 一 print 就 UnicodeEncodeError，检查全跑完了却死在汇报上。
    三层处置：① 先尝试切 UTF-8（绝大多数情况一步到位，零开销）；② 切不动就把 errors 降级成
    backslashreplace；③ 仍然编不出记号的流，套 `_SafeConsole` 兜底，并由返回值告诉调用方
    改用 ASCII 记号。幂等：重复调用不会层层套壳。
    """
    probe = "".join(_CONSOLE_MARKS.values())
    capable = True
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        if stream is None:
            continue
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="backslashreplace")
            except (ValueError, OSError, LookupError):
                try:
                    reconfigure(errors="backslashreplace")
                except (ValueError, OSError, LookupError):
                    pass
        if _stream_can_encode(stream, probe):
            continue
        capable = False
        if not isinstance(stream, _SafeConsole):
            setattr(sys, name, _SafeConsole(stream, getattr(stream, "encoding", None) or "ascii"))
    return capable


def console_marks() -> dict:
    """当前控制台可用的状态记号（不支持 emoji 时自动 ASCII 降级）。"""
    return dict(_CONSOLE_MARKS) if configure_console() else dict(_CONSOLE_ASCII)


def child_env(env=None) -> dict:
    """子进程环境：强制 UTF-8 stdio，免得子脚本在 GBK 控制台上打印时炸掉整次检查。"""
    base = dict(os.environ if env is None else env)
    base["PYTHONUTF8"] = "1"
    base["PYTHONIOENCODING"] = "utf-8"
    return base


TEXT_IO = {"encoding": "utf-8", "errors": "replace"}


# ── 版本号 ──────────────────────────────────────────────────────────────────
def parse_ver(s):
    """`V1.2.3` / `1.2` → (1, 2, 3) / (1, 2, 0)；解析失败 → None。"""
    if not s:
        return None
    m = re.search(r"[vV]?(\d+)\.(\d+)(?:\.(\d+))?", str(s).strip())
    if not m:
        return None
    return tuple(int(x) if x is not None else 0 for x in m.groups())


def bundle_version(skill_dir: Path = SKILL_DIR):
    p = skill_dir / VERSION_REL
    try:
        return p.read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def changelog_has_entry(root: Path, version: str) -> bool:
    """`版本变更历史.md`「变更记录」里是否有 `### <version>` 条目（bump 只改版本号，条目靠人补）。"""
    try:
        text = (root / CHANGELOG).read_text(encoding="utf-8")
    except OSError:
        return False
    return re.search(rf"^###\s+{re.escape(version)}(?:[\s（(]|$)", text, re.M) is not None


def changelog_head_consistency(root: Path, version: str):
    """变更记录最新条目（第一个 `### Vx.y.z（日期）`）须是当前版本，且日期与「当前范式版本」标记的最后更新日期一致。

    → 问题描述列表（空 = 一致）。bump_version.py 只改标记，条目是人工补的：补错位置或日期会被这里发现。
    """
    try:
        text = (root / CHANGELOG).read_text(encoding="utf-8")
    except OSError:
        return [f"{CHANGELOG} 不可读"]
    head = re.search(r"^###\s+(V\d+\.\d+\.\d+)(?:（(\d{4}-\d{2}-\d{2})）)?", text, re.M)
    mark = re.search(r"\*\*AIDP\s+(V\d+\.\d+\.\d+)\*\*(?:（最后更新：(\d{4}-\d{2}-\d{2})）)?", text)
    problems = []
    if head is None:
        return [f"{CHANGELOG} 没有任何 `### Vx.y.z（日期）` 条目"]
    if head.group(1) != version:
        problems.append(f"最新条目是 {head.group(1)}，应为当前版本 {version}（条目须放在「变更记录」最上方）")
    if mark and head.group(1) == mark.group(1) and head.group(2) != mark.group(2):
        problems.append(f"最新条目日期 {head.group(2)} 与标记最后更新日期 {mark.group(2)} 不一致")
    return problems


def changelog_version(root: Path):
    """`版本变更历史.md`「当前范式版本」标记 `**AIDP V<x.y.z>**`。"""
    try:
        text = (root / CHANGELOG).read_text(encoding="utf-8")
    except OSError:
        return None
    m = re.search(r"\*\*AIDP\s+(V\d+\.\d+\.\d+)\*\*", text)
    return m.group(1) if m else None


VERSION_RE = re.compile(r"^V\d+\.\d+(\.\d+)?$")
USER_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


# ── 目录骨架（scaffold 创建 / verify 校验的单一信源）─────────────────────────
PROJECT_DIRS = (
    ".aidp/agents", ".aidp/commands", ".aidp/rules", ".aidp/flows", ".aidp/reference",
    ".aidp/scripts", ".aidp/hooks", ".aidp/templates", ".aidp/skills",
    "code",
    "docs/init", "docs/architecture", "docs/references", "docs/audit", "docs/deployment",
    "docs/bugfix", "docs/design/detail", "docs/implementation", "docs/plans", "docs/prompts",
    "docs/prototype", "docs/reports", "docs/requirements", "docs/testing",
    "memory", "env",
)


def is_first_deployment_version(root: Path, version: str) -> bool:
    """`docs/deployment` 下没有更早的版本目录即首版（`归档` / `tools` 与非版本目录不计；按数字段比较）。

    与 `release_baseline_check.py::is_first_version` 同口径。首版没有「已有环境」可升级，不建增量目录。
    """
    mine = parse_ver(version)
    base = Path(root) / "docs/deployment"
    if mine is None or not base.is_dir():
        return True
    for child in base.iterdir():
        if not child.is_dir() or child.name in ("tools", "归档") or child.name == version:
            continue
        other = parse_ver(child.name) if VERSION_RE.match(child.name) else None
        if other is not None and other < mine:
            return False
    return True


def version_dirs(version: str, user: str, first: bool = False):
    """迭代级目录；first=True（首版）不含增量轨目录——增量轨回答「已有环境怎么升级」，首版无从谈起。"""
    incremental = () if first else (
        f"docs/deployment/{version}/sql/增量",
        f"docs/deployment/{version}/配置文件/增量",
    )
    dirs = (
        f"docs/requirements/{version}/产品提供",
        f"docs/requirements/{version}/研发需求",
        f"docs/design/detail/{version}",
        f"docs/prototype/{version}/code",
        f"docs/prototype/{version}/mockup",
        f"docs/deployment/{version}/sql/全量",
        f"docs/deployment/{version}/配置文件/全量",
        f"docs/deployment/{version}/部署流程",
        f"docs/testing/{version}/研发自测",
        f"docs/plans/{version}",
        f"docs/reports/{version}",
        f"docs/prompts/{version}",
        f"docs/bugfix/{version}",
        f"docs/implementation/{version}/{user}",
        f"memory/{version}/{user}/sprints",
    )
    return dirs + incremental


# 源码根标志：出现在 code/{side}/ 根下即缺 {子项目} 中间层
PROJECT_ROOT_MARKERS = {
    "src", "pom.xml", "build.gradle", "build.gradle.kts", "package.json", "go.mod",
    "requirements.txt", "pyproject.toml", "setup.py", "Cargo.toml", "composer.json",
}


def code_has_custom_subdirs(root: Path) -> bool:
    """code/ 下已有 frontend/backend/sql/skills 之外的非空子目录（保留原结构，不补建规范目录）。

    `skills` 是约定 18 已声明的可选落点（项目自研技能包），与 `check_code_layout` 的
    白名单一致——它存在不代表项目用了自定义代码布局，不应因此不补建 `code/frontend`/`code/backend`。
    """
    code = root / "code"
    if not code.is_dir():
        return False
    for item in code.iterdir():
        if item.is_dir() and not item.name.startswith(".") \
                and item.name not in ("sql", "frontend", "backend", "skills") and any(item.iterdir()):
            return True
    return False


def skeleton_dirs(root: Path, version: str, user: str, include_version: bool = True):
    dirs = list(PROJECT_DIRS)
    if include_version:
        dirs += list(version_dirs(version, user, first=is_first_deployment_version(root, version)))
    if not code_has_custom_subdirs(root):
        dirs += ["code/frontend", "code/backend"]
    return dirs


# ── 占位符渲染 ──────────────────────────────────────────────────────────────
PLACEHOLDER_RE = re.compile(r"\{\{(project|project_cn|user|version|date)\}\}")


def render(text: str, ctx: dict) -> str:
    return PLACEHOLDER_RE.sub(lambda m: str(ctx.get(m.group(1), m.group(0))), text)


# ── 记忆文件形态 ────────────────────────────────────────────────────────────
SHELL_BODY = "@AGENTS.md\n"
CUSTOM_HEADING = "## 项目自定义"
CUSTOM_MARK = "<!-- AIDP:PROJECT-CUSTOM"


STATUS_HEADING = "## 当前状态"
# 「当前状态」段里由 /memory-sync、/version、/sprint-* 维护的字段：升级时保留项目值
STATUS_FIELDS = ("当前版本", "当前开发者", "当前 Sprint", "Sprint 目标", "整体进度", "最后更新")
_STATUS_LINE_RE = re.compile(r"^- \*\*(.+?)\*\*[：:]")


def is_shell(text: str) -> bool:
    body = re.sub(r"<!--.*?-->", "", text or "", flags=re.S)
    lines = [l.strip() for l in body.splitlines() if l.strip() and not l.strip().startswith("#")]
    return bool(lines) and all(re.match(r"^@\.?/?AGENTS\.md$", l) for l in lines)


def read_text(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def memory_bodies(root: Path) -> dict:
    """{文件名: 正文}，只收非空、非 `@AGENTS.md` 薄壳的 CLAUDE.md / AGENTS.md。"""
    out = {}
    for name in ("AGENTS.md", "CLAUDE.md"):
        t = read_text(root / name)
        if t.strip() and not is_shell(t):
            out[name] = t
    return out


def memory_target(root: Path, agents) -> str:
    """正文应落的文件：无论启用哪些 Agent，恒为 `AGENTS.md`；`CLAUDE.md` 恒为 `@AGENTS.md` 薄壳。

    参数 `root` / `agents` 仅为调用方签名兼容：落点与 Agent 组合、已有正文位置都无关，
    旧项目正文在 CLAUDE.md 时由 `scaffold.sync_memory_file` 迁入，而不是靠落点判定回避迁移。
    """
    return "AGENTS.md"


def looks_like_aidp_body(text: str) -> bool:
    return "## 当前状态" in text and "核心约定" in text


def custom_section(text: str) -> str:
    """记忆文件「项目自定义」段正文（不含标题）；无该段 → ""。"""
    idx = text.find("\n" + CUSTOM_HEADING)
    if idx < 0:
        return ""
    return text[idx + len(CUSTOM_HEADING) + 1:]


def _section_span(lines: list, heading: str):
    """`heading` 所在行到下一个同级（`## `）标题或 `---` 分隔线之前的行区间；无 → None。"""
    try:
        start = next(i for i, l in enumerate(lines) if l.strip() == heading)
    except StopIteration:
        return None
    end = len(lines)
    for j in range(start + 1, len(lines)):
        if lines[j].startswith("## ") or lines[j].strip() == "---":
            end = j
            break
    return start, end


def _merge_memory_sections(old: str, new_rendered: str) -> str:
    """项目记忆文件升级的确定性合并（按锚点，不做语义改写）。

    - 「项目自定义」段之前：取新模板正文；
    - 其中「当前状态」段：`STATUS_FIELDS` 各行取旧文件的值；旧段里新模板没有的其他 `- **X**：` 行追加保留；
    - 「项目自定义」段（含标题）：旧文件原样保留；旧文件无该段 → 用新模板的空段。
    """
    new_idx = new_rendered.find("\n" + CUSTOM_HEADING)
    head = new_rendered if new_idx < 0 else new_rendered[:new_idx + 1]
    old_idx = old.find("\n" + CUSTOM_HEADING)
    if old_idx >= 0:
        tail = old[old_idx + 1:]
    else:
        tail = "" if new_idx < 0 else new_rendered[new_idx + 1:]

    old_lines, head_lines = old.splitlines(), head.splitlines()
    old_span, new_span = _section_span(old_lines, STATUS_HEADING), _section_span(head_lines, STATUS_HEADING)
    if old_span and new_span:
        old_vals, old_extra = {}, []
        for l in old_lines[old_span[0] + 1:old_span[1]]:
            m = _STATUS_LINE_RE.match(l)
            if m:
                old_vals[m.group(1).strip()] = l
        new_keys = set()
        out = []
        for l in head_lines[new_span[0] + 1:new_span[1]]:
            m = _STATUS_LINE_RE.match(l)
            if m:
                key = m.group(1).strip()
                new_keys.add(key)
                if key in STATUS_FIELDS and key in old_vals:
                    l = old_vals[key]
            out.append(l)
        old_extra = [line for k, line in old_vals.items() if k not in new_keys]
        if old_extra:
            last = max((i for i, l in enumerate(out) if _STATUS_LINE_RE.match(l)), default=len(out) - 1)
            out[last + 1:last + 1] = old_extra
        head_lines[new_span[0] + 1:new_span[1]] = out
        head = "\n".join(head_lines) + "\n"
    head = head.rstrip("\n") + "\n\n" if tail else head
    return head + tail if tail else head


def memory_managed_text(text: str) -> str:
    """只剥离明确归项目维护的 custom 与固定状态值，其余内容参与差异判断。"""
    lines = text.split("\n" + CUSTOM_HEADING, 1)[0].splitlines()
    span = _section_span(lines, STATUS_HEADING)
    if span:
        for i in range(span[0] + 1, span[1]):
            match = _STATUS_LINE_RE.match(lines[i])
            if match and match.group(1).strip() in STATUS_FIELDS:
                lines[i] = f"- **{match.group(1).strip()}**：<project-state>"
    return "\n".join(lines).replace("{{AIDP_HOME}}", ".aidp").replace(
        ".claude/aidp", ".aidp").replace(".agents/aidp", ".aidp").replace(
        ".claude/", ".aidp/").replace(".agents/", ".aidp/").strip()


# 完整记忆章节外置后的对应入口。只帮助迁移新增注解，绝不搬运旧模板正文。
MEMORY_REFERENCE_SECTIONS = {
    "## 核心约定（必须遵守）": "reference/core-conventions.md",
    "## 核心约定": "reference/core-conventions.md",
    "## ★ 多 Agent 兼容（Claude Code / Codex / DeepSeek Harness）": "reference/task-routing.md",
    "## ★ 常用命令速查": "reference/task-routing.md",
    "## ★ Sprint 命令清单 + 意图路由": "reference/task-routing.md",
    "## Agent 激活路由": "reference/task-routing.md",
    "## ★ 命令 vs Skill 关系说明": "reference/task-routing.md",
    "## 本项目使用的 Skills": "reference/task-routing.md",
    "## 初始化输入文件清单": "reference/task-routing.md",
    "## AIDP 范式文档索引": "reference/task-routing.md",
}


def _added_inline_comment(before: list, local: list) -> str:
    """只识别旧行原文后新增的完整 HTML 注解，不把改写规则视为注解。"""
    if len(before) != 1 or len(local) != 1 or not before[0].strip():
        return ""
    if not local[0].startswith(before[0]):
        return ""
    suffix = local[0][len(before[0]):].strip()
    return suffix if re.fullmatch(r"<!--[^<>]*-->", suffix) else ""


def merge_memory_upgrade(old: str, new_rendered: str, previous=None, evidence=None) -> str:
    """旧模板三方合并；歧义时保持原文，调用方必须入现有改写队列。

    只搬运独立新增段落；模板修改/删除、同节上游变动、缺基线均保守待改写。
    绝不把整个旧模板塞入 custom。evidence 包含待裁决的实际原文。
    """
    evidence = evidence if evidence is not None else []
    current, incoming = memory_managed_text(old), memory_managed_text(new_rendered)
    if previous is None:
        if current != incoming:
            evidence.append({"reason": "missing-baseline", "project": old, "incoming": new_rendered})
            return old
        return _merge_memory_sections(old, new_rendered)
    before, local = memory_managed_text(previous).splitlines(), current.splitlines()
    local_raw = old.split("\n" + CUSTOM_HEADING, 1)[0].strip().splitlines()
    before_raw = previous.split("\n" + CUSTOM_HEADING, 1)[0].strip().splitlines()
    fresh_raw = new_rendered.split("\n" + CUSTOM_HEADING, 1)[0].strip().splitlines()
    additions, status_additions = [], []

    def section(lines, index):
        start = max((i for i in range(min(index + 1, len(lines)))
                     if lines[i].startswith("## ")), default=0)
        end = next((i for i in range(start + 1, len(lines))
                    if lines[i].startswith("## ")), len(lines))
        return lines[start] if lines else "", "\n".join(lines[start:end]).strip()

    fresh = incoming.splitlines()
    for op, a, b, c, d in SequenceMatcher(None, before, local, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        fragment = "\n".join(local_raw[c:d]).strip()
        if not fragment and not "\n".join(before[a:b]).strip():
            continue
        heading, baseline_section = section(before, max(a - 1, 0))
        matches = [i for i, line in enumerate(fresh) if line == heading]
        new_section = section(fresh, matches[0])[1] if len(matches) == 1 else ""
        independent = (op == "insert" and fragment
                       and (c == 0 or not local[c - 1].strip() or not local[c].strip())
                       and (d == len(local) or not local[d].strip() or not local[d - 1].strip())
                       and not any(line.startswith(("#", "```", "~~~", "<!--", "|"))
                                   for line in local[c:d] if line.strip()))
        if op == "insert" and heading == STATUS_HEADING and fragment:
            independent = True
        reference = MEMORY_REFERENCE_SECTIONS.get(heading)
        relocated = bool(reference and reference in new_rendered)
        # 外置章节允许搬运可证明仅追加的注解；正文改写仍入队，不以迁移为由抹掉。
        comment = _added_inline_comment(before[a:b], local[c:d]) if op == "replace" else ""
        if relocated and comment:
            fragment = _added_inline_comment(before_raw[a:b], local_raw[c:d])
            independent = bool(fragment)
        # 规则性追加即使行级不重叠，也不能证明与新版其他规则相容。
        if re.search(r"必须|禁止|不|仅|只|需|跳过|允许|应当|优先|覆盖|忽略|约束|约定|规则|默认|要求|"
                     r"\b(?:must|never|always|skip|override|ignore|only|shall|should|not)\b", fragment, re.I):
            independent = False
        if independent and (baseline_section == new_section or relocated or heading == STATUS_HEADING):
            (status_additions if heading == STATUS_HEADING else additions).append(fragment)
        else:
            evidence.append({"reason": "template-project-conflict", "section": heading,
                             "baseline": "\n".join(before_raw[a:b]), "project": fragment,
                             "incoming": section(fresh_raw, matches[0])[1]
                             if len(matches) == 1 else new_rendered})
    if evidence:
        return old
    merged = _merge_memory_sections(old, new_rendered)
    if status_additions:
        # 基础合并已保留额外状态键，只补完整散文。
        lines = merged.splitlines()
        span = _section_span(lines, STATUS_HEADING)
        if span:
            extra = [line for block in status_additions for line in block.splitlines()
                     if not _STATUS_LINE_RE.match(line)]
            if any(line.strip() for line in extra):
                prose = "\n".join(extra).strip().splitlines()
                end = span[1]
                while end > span[0] and not lines[end - 1].strip():
                    end -= 1
                lines[end:span[1]] = [""] + prose + [""]
                merged = "\n".join(lines) + "\n"
    if additions:
        if "\n" + CUSTOM_HEADING not in merged:
            merged = merged.rstrip() + "\n\n" + CUSTOM_HEADING + "\n"
        merged = merged.rstrip() + "\n\n" + "\n\n".join(additions) + "\n"
    return merged


# ── gitignore 托管区 ────────────────────────────────────────────────────────
GITIGNORE_BEGIN = "# >>> AIDP-GITIGNORE-MANAGED:BEGIN >>>"
GITIGNORE_END = "# <<< AIDP-GITIGNORE-MANAGED:END <<<"


_VISIBILITY_TAG_RE = re.compile(r"^#@(public|internal) ?(.*)$")


def apply_visibility_tags(tpl_text: str, visibility: str = "public") -> str:
    """模板按项目性质（project.visibility 的 effective 值）条件渲染：`#@public ` / `#@internal ` 前缀的行
    只在对应性质下保留（去掉前缀），其余行恒保留。用于「凭据不入库」类措辞：internal 项目不下发这类禁令。"""
    out = []
    for line in tpl_text.splitlines():
        m = _VISIBILITY_TAG_RE.match(line)
        if m is None:
            out.append(line)
        elif m.group(1) == visibility:
            out.append(m.group(2))
    return "\n".join(out) + ("\n" if tpl_text.endswith("\n") else "")


def gitignore_block(tpl_text: str, visibility: str = "public") -> list:
    lines = apply_visibility_tags(tpl_text, visibility).splitlines()
    if GITIGNORE_BEGIN in lines and GITIGNORE_END in lines:
        return lines[lines.index(GITIGNORE_BEGIN):lines.index(GITIGNORE_END) + 1]
    return [GITIGNORE_BEGIN] + lines + [GITIGNORE_END]


def _gi_norm(rule: str) -> str:
    return rule.strip().lstrip("/").rstrip("/")


def merge_gitignore(existing, tpl_text: str, visibility: str = "public") -> str:
    """返回同步后的 .gitignore 文本：托管区整块替换，区外项目规则原样保留。

    无标记的既有文件首次收编：与托管区重复的规则行移入托管区，其余留作项目自定义。
    """
    block = gitignore_block(tpl_text, visibility)
    if existing is None:
        return "\n".join(block) + "\n"
    lines = existing.splitlines()
    if GITIGNORE_BEGIN in lines and GITIGNORE_END in lines:
        b, e = lines.index(GITIGNORE_BEGIN), lines.index(GITIGNORE_END)
        return "\n".join(lines[:b] + block + lines[e + 1:]).rstrip("\n") + "\n"
    owned = {_gi_norm(l) for l in block if l.strip() and not l.strip().startswith("#")}
    kept = [l for l in lines if not (l.strip() and not l.strip().startswith("#")
                                     and _gi_norm(l) in owned)]
    # 折叠只剩标题注释、规则已被收编的小节
    out = []
    for i, l in enumerate(kept):
        if re.match(r"^#\s*===.*===\s*$", l.strip()):
            has_rule = False
            for nxt in kept[i + 1:]:
                s = nxt.strip()
                if re.match(r"^#\s*===.*===\s*$", s):
                    break
                if s and not s.startswith("#"):
                    has_rule = True
                    break
            if not has_rule:
                continue
        out.append(l)
    while out and not out[0].strip():
        out.pop(0)
    while out and not out[-1].strip():
        out.pop()
    parts = block[:]
    if out:
        parts += ["", "# === 项目自定义忽略规则（托管区之外，升级不覆盖）==="] + out
    return "\n".join(parts).rstrip("\n") + "\n"


# ── 用户填充型契约 ──────────────────────────────────────────────────────────
def _uf_load(root: Path) -> dict:
    try:
        return json.loads((root / USER_FILLABLE_BASELINE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def uf_record(root: Path, label: str, blob: bytes):
    data = _uf_load(root)
    data[label] = sha256(blob)
    try:
        write_text_lf(root / USER_FILLABLE_BASELINE,
                      json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    except OSError:
        pass


def _has_user_content(cur_text: str, tpl_text: str) -> bool:
    if cur_text == tpl_text:
        return False
    tpl_lines = {l.strip() for l in tpl_text.splitlines() if l.strip()}
    return any(l.strip() and l.strip() not in tpl_lines for l in cur_text.splitlines())


def decide_user_fillable(root: Path, label: str, cur_blob: bytes, new_bytes: bytes,
                         prev_delivered=None) -> str:
    """项目会填写 / 改写的下发文件（用户填充型契约、docs 结构性 README、memory/README.md）的处置：
    `uptodate` | `refresh` | `keep`。

    权威判据是指纹台账 `.aidp-user-fillable.json`（记「上次写给项目、且已合并进项目的骨架」指纹）：
    - 项目文件与台账骨架逐字节相等 ⇒ 未填写 ⇒ `refresh`；
    - 已填写，但新骨架与台账骨架相同 ⇒ 骨架没变、无可合并 ⇒ `uptodate`（不入队）；
    - 已填写且骨架变了 ⇒ `keep`（调用方入语义改写队列；finalize 收口时把台账推进到新骨架）。
    台账缺失时依次回落：与上一版 bundle 下发件（`prev_delivered`）相等 ⇒ `refresh`；内容比对（只朝「保护」一侧失真）。
    """
    if cur_blob == new_bytes:
        return "uptodate"
    recorded = _uf_load(root).get(label)
    if recorded is not None:
        if recorded == sha256(cur_blob):
            return "refresh"
        return "uptodate" if recorded == sha256(new_bytes) else "keep"
    if prev_delivered is not None and prev_delivered == cur_blob:
        return "refresh"
    cur = cur_blob.decode("utf-8", errors="replace")
    new = new_bytes.decode("utf-8", errors="replace")
    return "keep" if (not cur or _has_user_content(cur, new)) else "refresh"


# ── 语义改写队列 ────────────────────────────────────────────────────────────
QUEUE_HEADER = (
    "# AIDP 语义改写待办清单（每行：<项目内目标相对路径>\\t<新版模板相对路径>\\t<入队时目标文件 sha256>）\n"
    "# 处理方式：逐行 Read 目标文件与新版模板 → 以模板的结构/术语/路径为准、保留项目自有内容改写 → Write。\n"
    "# 模板中的 {{project}} {{user}} {{version}} {{date}} 按本项目实际值替换。\n"
    "# 全部处理完【不要手工删除本文件】：跑 finalize_upgrade.py，它逐条核验目标文件已改写后删除本文件并收口；\n"
    "# 确认某条无需改动时，用 finalize_upgrade.py --accept <目标路径> 显式标记。\n"
    "# 可选第四列为 JSON 差异证据；主记忆冲突须对照 baseline/project/incoming，保留项目约束于有效正文后再收口。\n\n"
)
# 历史（降层前）的安装位。⛔ 保留只为认出未迁移的存量项目，**不再是当前落点**。
LEGACY_INSTALLED_SKILL_REL = f".aidp/skills/{SKILL_NAME}"
# 脚手架 SKILL 在项目里**可能**的安装位，按优先级。运行根降层后它落在 `<运行根>/skills/<名>`；
# ⛔ 别再写死 `.aidp/skills/…` —— 那是降层前的位置，下游根本没有 `.aidp/`，于是
# 「上一版下发件」「上一版契约指纹」两处比对**恒取空**，判据静默退化成内容启发式。
INSTALLED_SKILL_RELS = (f".claude/skills/{SKILL_NAME}", f".agents/skills/{SKILL_NAME}",
                        LEGACY_INSTALLED_SKILL_REL)


def installed_skill_candidates(root: Path):
    """`INSTALLED_SKILL_RELS` 中**实际装着** SKILL 的那些；一个都没装到时原样返回全表。"""
    root = Path(root)
    hit = [rel for rel in INSTALLED_SKILL_RELS if (root / rel / "SKILL.md").is_file()]
    return hit or list(INSTALLED_SKILL_RELS)


def installed_skill_dir(root: Path, marker: str = "SKILL.md"):
    """项目里已安装的脚手架 SKILL 目录（找不到返回 None）。

    `marker` = 调用方真正要读的那个文件的相对路径。⛔ 别一律按 `SKILL.md` 找：
    未迁移的存量项目里，上一版脚手架可能只留下 `assets/CONTRACT_MANIFEST.json`
    这类产物而没有完整的 SKILL 目录 —— 按 `SKILL.md` 找会返回 None，
    于是「上一版契约指纹」取空、分类静默退化成 unclassified。
    """
    root = Path(root)
    for rel in INSTALLED_SKILL_RELS:
        if (root / rel / marker).is_file():
            return root / rel
    return None


def queue_entries(root: Path) -> list:
    p = root / REWRITE_QUEUE_FILE
    if not p.is_file():
        return []
    return [l.strip() for l in read_text(p).splitlines() if l.strip() and not l.strip().startswith("#")]


def parse_queue_entry(line: str) -> dict:
    parts = line.split("\t", 3)
    entry = {"target": parts[0], "template": parts[1] if len(parts) > 1 else "",
             "before": parts[2] if len(parts) > 2 else ""}
    if len(parts) > 3:
        entry["evidence"] = json.loads(parts[3])
    return entry


def project_template_rel(root: Path, tpl: Path) -> str:
    """队列模板路径指向项目内的脚手架 SKILL 安装位。"""
    tpl = Path(tpl)
    try:
        relative = tpl.resolve().relative_to(SKILL_DIR.resolve()).as_posix()
        # ⛔ 判据是「SKILL 装在哪」，不是「有没有那个降层前的中间目录」：
        #    原先靠 `.agents/aidp` / `.claude/aidp` 存在与否分流，降层后两者都不存在，
        #    于是队列里的模板路径全部回落到根本不存在的 `.aidp/skills/…`。
        skill = installed_skill_candidates(Path(root))[0]
        return f"{skill}/{relative}"
    except ValueError:
        pass
    try:
        return tpl.resolve().relative_to(Path(root).resolve()).as_posix()
    except ValueError:
        return tpl.name


def ledger_label(target_rel: str) -> str:
    """队列目标路径 → 指纹台账键（`.aidp/` 下的契约去前缀；docs / memory 文件原样）。"""
    return target_rel[len(".aidp/"):] if target_rel.startswith(".aidp/") else target_rel


def enqueue(root: Path, rel: str, tpl: Path, evidence=None):
    entries = queue_entries(root)
    if any(parse_queue_entry(e)["target"] == rel for e in entries):
        return False
    target = root / rel
    before = sha256(target.read_bytes()) if target.is_file() else ""
    line = f"{rel}\t{project_template_rel(root, tpl)}\t{before}"
    if evidence:
        line += "\t" + json.dumps(evidence, ensure_ascii=False)
    entries.append(line)
    write_text_lf(root / REWRITE_QUEUE_FILE, QUEUE_HEADER + "\n".join(entries) + "\n")
    return True


# ── 备份与保留策略 ──────────────────────────────────────────────────────────
BACKUP_RE = re.compile(r"^\.aidp-backup-(\d{14,20})$")
PRUNE_KEEP_LAST_DEFAULT = 1
PRUNE_KEEP_DAYS_DEFAULT = 7
BACKUP_HYGIENE_MAX_DIRS = 2
BACKUP_HYGIENE_MAX_BYTES = 100 * 1024 * 1024


def _stamp(digits: str, path: Path):
    for fmt, n in (("%Y%m%d%H%M%S%f", 20), ("%Y%m%d%H%M%S", 14)):
        if len(digits) == n:
            try:
                return datetime.strptime(digits, fmt)
            except ValueError:
                break
    try:
        return datetime.fromtimestamp(path.stat().st_mtime)
    except OSError:
        return None


def dir_size(path: Path) -> int:
    total = 0
    for p in path.rglob("*"):
        try:
            if p.is_file() and not p.is_symlink():
                total += p.stat().st_size
        except OSError:
            continue
    return total


def human_size(n: int) -> str:
    size = float(n)
    for unit in ("B", "KB", "MB"):
        if size < 1024:
            return f"{size:.0f}{unit}" if unit == "B" else f"{size:.1f}{unit}"
        size /= 1024.0
    return f"{size:.1f}GB"


def scan_backups(root: Path):
    """仓库根下目录名**严格匹配** `.aidp-backup-<时间戳>` 的备份，新 → 旧。"""
    found = []
    if root.is_dir():
        for child in root.iterdir():
            if child.is_dir() and not child.is_symlink():
                m = BACKUP_RE.match(child.name)
                if m:
                    found.append((child, _stamp(m.group(1), child)))
    found.sort(key=lambda t: t[1] or datetime.min, reverse=True)
    return found


def prune_backups(root: Path, keep_last=PRUNE_KEEP_LAST_DEFAULT, keep_days=PRUNE_KEEP_DAYS_DEFAULT,
                  dry_run=False, now=None, protected=()) -> dict:
    """保留「最近 N 个 ∪ 天数内 ∪ protected 目录名」；keep_last<=0 不清理。"""
    result = {"removed": [], "kept": [], "failed": [], "disabled": False, "dry_run": dry_run}
    if keep_last is not None and keep_last <= 0:
        result["disabled"] = True
        return result
    now = now or datetime.now()
    protected = set(protected)
    cutoff = now - timedelta(days=keep_days) if keep_days and keep_days > 0 else None
    for rank, (path, stamp) in enumerate(scan_backups(root)):
        by_count = rank < keep_last
        by_age = cutoff is not None and (stamp is None or stamp >= cutoff)
        if by_count or by_age or path.name in protected:
            result["kept"].append(path.name)
            continue
        if dry_run:
            result["removed"].append(path.name)
            continue
        try:
            shutil.rmtree(path)
            result["removed"].append(path.name)
        except OSError:
            result["failed"].append(path.name)
    return result


# ── git 小工具 ──────────────────────────────────────────────────────────────
def git(root: Path, *args, check=False):
    try:
        return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                              check=check, env=child_env(), **TEXT_IO)
    except (OSError, subprocess.SubprocessError):
        return None


def git_user(root: Path):
    r = git(root, "config", "user.name")
    return r.stdout.strip() if r is not None and r.returncode == 0 else ""


def git_tracked(root: Path, rel: str) -> bool:
    r = git(root, "ls-files", "--error-unmatch", "--", rel)
    return r is not None and r.returncode == 0


def move_path(root: Path, src_rel: str, dst_rel: str, copy=False):
    """已跟踪用 git mv（保留历史），否则普通移动；copy=True 时复制。"""
    src, dst = root / src_rel, root / dst_rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    if copy:
        if src.is_dir():
            shutil.copytree(src, dst, dirs_exist_ok=True)
        else:
            shutil.copy2(src, dst)
        return "copy"
    listed = git(root, "ls-files", "--", src_rel)
    if listed is not None and listed.returncode == 0 and listed.stdout.strip():
        r = git(root, "mv", src_rel, dst_rel)
        if r is not None and r.returncode == 0:
            return "git mv"
    shutil.move(str(src), str(dst))
    return "move"


# ── 项目侧共享脚本加载（readme_policy 等）──────────────────────────────────
def load_project_module(name: str):
    """从脚手架 bundle（`assets/aidp/scripts`）或模板仓库 `.aidp/scripts` 加载模块。"""
    bases = [BUNDLE_AIDP / "scripts"]
    aidp = template_aidp()
    if aidp:
        bases.append(aidp / "scripts")
    for base in bases:
        p = base / f"{name}.py"
        if p.is_file():
            spec = importlib.util.spec_from_file_location(f"_aidp_{name}", p)
            mod = importlib.util.module_from_spec(spec)
            # ⛔ 不写字节码：bundle 是镜像产物，落下 __pycache__ 会被 mirror --check 判为漂移
            saved, sys.dont_write_bytecode = sys.dont_write_bytecode, True
            try:
                spec.loader.exec_module(mod)
            finally:
                sys.dont_write_bytecode = saved
            return mod
    raise ImportError(f"找不到 {name}.py（脚手架 bundle 缺失？先跑 mirror_to_bundle.py）")


def is_template_project(root: Path) -> bool:
    """AIDP 模板项目自身：携带 `版本变更历史.md` + 下发记忆源 `.aidp/AIDP-AGENTS.md`
    + 脚手架 skill 真源（根级 `skills/aidp-code-engineer/`，兼容历史 `.aidp/skills/` 落点），
    且未被脚手架打过版本戳。"""
    import scaffold_marker  # 同目录
    if scaffold_marker.is_downstream(root):
        return False
    return ((root / CHANGELOG).is_file()
            and (root / PARADIGM_MEMORY_REL).is_file()
            and ((root / TEMPLATE_SKILL_REL / "SKILL.md").is_file()
                 or installed_skill_dir(root) is not None))
