#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""migrate.py —— 项目扫描与已有内容保全（`scaffold.py` 的 detect / migrate 依赖本模块）。

职责：
  · 扫描已有代码单元，按 `code/frontend|backend/{子项目}` 约定给出建议（只建议，从不移动代码）；
  · 扫描 docs/ 下非标准目录，给出对应的 AIDP 落点建议（目录内文件按启发式再给逐文件建议）；
  · 读取 context-path / spring.application.name / vite base / package 名，作为 `{子项目}` 目录名的首选建议；
  · 发现含 SKILL.md / manifest.json 的非代码单元目录（供外部 AI 客户端调用本项目的技能包），建议落 `code/skills/`；
  · 迁移后把「旧路径 → 新路径」落盘成对照表（`record-moves`，`place-inputs` 自动记）；
  · 按对照表生成「路径引用同步清单」（`sync-paths`：.gitignore / .dockerignore / Dockerfile / 脚本 / CI / 文档链接里的旧路径），
    可选 `--apply` 做确定性替换——清单恒先落盘，文档里的行内引用只列不改；
  · 检测项目根的产品输入（PRD 文档 / 原型目录），经确认后归位到本版本目录；
  · 把已有 CLAUDE.md / AGENTS.md 的用户内容合并进项目记忆文件的「项目自定义」段。

CLI：
    python3 migrate.py scan <root> [--json]
    python3 migrate.py place-inputs <root> --version V0.1.0 [--only a,b] [--copy] [--json]
    python3 migrate.py record-moves <root> --version V0.1.0 --move 旧路径=新路径 [--move …] [--json]
    python3 migrate.py sync-paths <root> --version V0.1.0 [--apply] [--json]

退出码：0 成功 · 2 参数错误
"""
import argparse
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import scaffold_lib as L  # noqa: E402

ENTRY_FILES = ("package.json", "pom.xml", "build.gradle", "build.gradle.kts", "go.mod",
               "requirements.txt", "pyproject.toml", "setup.py", "Cargo.toml", "composer.json",
               "Gemfile", "pubspec.yaml")
SKIP_DIRS = {".git", ".aidp", ".claude", ".codex", ".dsh", ".agents", ".github", "node_modules",
             "dist", "build", "target", "vendor", "out", "coverage", "__pycache__", ".venv", "venv",
             "docs", "memory", "env"}
FRONTEND_DEPS = ("vue", "react", "@angular/core", "vite", "next", "nuxt", "svelte", "webpack",
                 "@vitejs/plugin-vue", "element-plus", "antd")
BACKEND_DEPS = ("express", "koa", "@nestjs/core", "fastify", "egg", "hapi")
FRONTEND_NAMES = re.compile(r"(^|[-_])(web|frontend|front|ui|admin|portal|client|h5|app-web|console)($|[-_])", re.I)
BACKEND_NAMES = re.compile(r"(^|[-_])(server|backend|back|api|service|svc)($|[-_])", re.I)
SOURCE_SUFFIX = {".py", ".js", ".ts", ".tsx", ".jsx", ".vue", ".java", ".kt", ".go", ".rs", ".php",
                 ".rb", ".cs", ".c", ".cpp", ".swift", ".dart", ".scala"}

LEGACY_DOC_DIRS = {
    "docs/ui": "docs/prototype/{version}/",
    "docs/api": "docs/references/",
    "docs/test": "docs/testing/{version}/",
    "docs/tests": "docs/testing/{version}/",
    "docs/review": "docs/reports/{version}/",
    "docs/design/architecture": "docs/architecture/",
    "docs/prd": "docs/requirements/{version}/产品提供/",
    "docs/deploy": "docs/deployment/{version}/",
}
STANDARD_DOC_DIRS = {"init", "architecture", "references", "audit", "deployment", "bugfix", "design",
                     "implementation", "plans", "prompts", "prototype", "reports", "requirements", "testing"}

# 供外部 AI 客户端调用本项目接口 / MCP 的技能包：目录含这些标记文件（项目特例，可选落点 code/skills/）
SKILL_PACKAGE_MARKERS = ("SKILL.md", "manifest.json")

# docs 非标准目录里逐文件的落点启发式（按文件名关键词；先命中者胜）
DOC_FILE_HEURISTICS = (
    ("接口契约", re.compile(r"(接口|契约|api|openapi|swagger|contract)", re.I), "docs/design/detail/{version}/"),
    ("升级与验收", re.compile(r"(升级|验收|迁移|upgrade|acceptance|migration)", re.I), "docs/deployment/{version}/部署流程/"),
    ("对接说明", re.compile(r"(对接|集成|接入|integration|sdk|mcp)", re.I), "docs/references/{version}/"),
)
DOC_TEXT_EXT = {".md", ".markdown", ".txt", ".rst"}
MOVE_TABLE_REL = "docs/references/{version}/路径迁移对照表.md"

PRD_NAME = re.compile(r"(prd|需求|产品|requirement)", re.I)
PRD_EXT = {".md", ".markdown", ".docx", ".doc", ".pdf"}
PRD_EXCLUDE = {"readme.md", "版本变更历史.md", "版本更新日志.md", "changelog.md", "agents.md", "claude.md"}
PROTO_NAME = re.compile(r"(prototype|原型|mockup|高保真)", re.I)
MOCKUP_EXT = {".png", ".jpg", ".jpeg", ".gif", ".svg", ".pdf", ".sketch", ".fig", ".xd", ".psd", ".webp"}


# ── 代码单元 ────────────────────────────────────────────────────────────────
def _side(unit: Path) -> str:
    pkg = unit / "package.json"
    if pkg.is_file():
        try:
            data = json.loads(pkg.read_text(encoding="utf-8"))
            deps = set({**(data.get("dependencies") or {}), **(data.get("devDependencies") or {})})
        except (OSError, ValueError, TypeError):
            deps = set()
        if any(d in deps for d in FRONTEND_DEPS):
            return "frontend"
        if any(d in deps for d in BACKEND_DEPS):
            return "backend"
    if any((unit / f).is_file() for f in ENTRY_FILES if f != "package.json"):
        return "frontend" if FRONTEND_NAMES.search(unit.name) else "backend"
    if FRONTEND_NAMES.search(unit.name):
        return "frontend"
    if BACKEND_NAMES.search(unit.name):
        return "backend"
    return "frontend" if pkg.is_file() else "unknown"


# ── {子项目}名 首选建议：访问前缀 / 应用名 / vite base / package 名 ─────────────────
_DIR_NAME_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
CONFIG_NAME_RE = re.compile(r"^(application|bootstrap)(-[\w.\-]+)?\.(ya?ml|properties)$", re.I)
VITE_CONFIG_RE = re.compile(r"^vite\.config\.(ts|js|mjs|cjs|mts|cts)$")
VITE_BASE_RE = re.compile(r"""\bbase\s*:\s*['"]([^'"]*)['"]""")
FRONTEND_SUFFIX_RE = re.compile(r"(-|_)(web|frontend|front|ui|h5|admin|portal|client|app)$", re.I)


def _plain_value(value: str):
    """配置值 → 可用字面量：去引号 / 行内注释；`${ENV:默认}` 取默认；无默认的引用返回 None。"""
    value = value.strip()
    if value[:1] in "'\"":
        quote = value[0]
        end = value.find(quote, 1)
        value = value[1:end] if end > 0 else value[1:]
    else:
        value = re.split(r"\s+#", value, 1)[0].strip()
    m = re.fullmatch(r"\$\{[^:}]*:([^}]*)\}", value)
    if m:
        value = m.group(1)
    return None if not value or "${" in value else value


def _config_values(path: Path, wanted: dict) -> dict:
    """从 application/bootstrap 的 .properties / .yml 取 wanted={标签: (全路径…)} 的值；不依赖 PyYAML。"""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {}
    out, stack = {}, []
    for raw in lines:
        stripped = raw.strip()
        if not stripped or stripped.startswith(("#", "!", "---")):
            continue
        if path.suffix.lower() == ".properties":
            if "=" not in stripped:
                continue
            key, _, val = stripped.partition("=")
            full, value = key.strip(), val
        else:
            if stripped.startswith("- "):
                continue
            m = re.match(r"^([^:#\s][^:]*?)\s*:(?:\s+(.*))?$", stripped)
            if not m:
                continue
            indent = len(raw) - len(raw.lstrip(" "))
            while stack and stack[-1][0] >= indent:
                stack.pop()
            stack.append((indent, m.group(1).strip().strip("'\"")))
            full, value = ".".join(k for _, k in stack), (m.group(2) or "")
            if not value.strip():
                continue
        for label, keys in wanted.items():
            if full in keys and label not in out:
                plain = _plain_value(value)
                if plain:
                    out[label] = plain
    return out


def _clean_name(raw: str):
    name = raw.strip().strip("/").split("/")[0].strip()
    return name if name and _DIR_NAME_OK.match(name) else None


def _package_name(unit: Path):
    try:
        raw = json.loads((unit / "package.json").read_text(encoding="utf-8")).get("name")
    except (OSError, ValueError, AttributeError):
        return None
    return _clean_name(raw.split("/")[-1]) if isinstance(raw, str) else None


def name_hints(unit: Path, side: str) -> list:
    """`{子项目}` 目录名的候选，按优先级排序：访问前缀（context-path / vite base）> 应用名 / 包名。

    每项 `{"value", "source", "file"}`；只读文件、不推断不存在的值，没有任何线索时返回空列表。
    """
    hints = []

    def add(value, source, file):
        if value and all(h["value"] != value for h in hints):
            hints.append({"value": value, "source": source,
                          "file": file.relative_to(unit).as_posix() if file != unit else "."})

    configs = []
    if side != "frontend":
        for base in (unit, unit / "src" / "main" / "resources", unit / "src" / "main" / "resources" / "config",
                     unit / "resources"):
            if base.is_dir():
                configs += sorted(p for p in base.iterdir() if p.is_file() and CONFIG_NAME_RE.match(p.name))
        for cfg in configs:
            vals = _config_values(cfg, {"context-path": ("server.servlet.context-path", "server.context-path",
                                                         "server.servlet.contextPath"),
                                        "app-name": ("spring.application.name",)})
            add(_clean_name(vals.get("context-path", "")), "context-path", cfg)
        for cfg in configs:
            vals = _config_values(cfg, {"app-name": ("spring.application.name",)})
            add(_clean_name(vals.get("app-name", "")), "spring.application.name", cfg)
    if side != "backend":
        for cfg in sorted(p for p in unit.iterdir() if p.is_file() and VITE_CONFIG_RE.match(p.name)) if unit.is_dir() else []:
            try:
                text = cfg.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            m = VITE_BASE_RE.search(text)
            prefix = _clean_name(m.group(1)) if m and m.group(1).strip("/.") else None
            if prefix:
                add(prefix if FRONTEND_SUFFIX_RE.search(prefix) else prefix + "-web", "vite-base", cfg)
    pkg = _package_name(unit)
    if pkg:
        add(pkg, "package-name", unit / "package.json")
    return hints


def detect_code_units(root: Path, project: str = "") -> list:
    """已有代码单元（含构建描述文件的目录，至多 3 层），附 AIDP 落点建议。"""
    root = root.resolve()
    project = project or root.name
    units = []

    def visit(d: Path, depth: int):
        if depth > 3 or d.name in SKIP_DIRS or d.name.startswith(".aidp-backup-"):
            return
        if d != root and (d.name.startswith(".") or PROTO_NAME.search(d.name)):
            return
        # 自研技能包（约定 18 可选落点 code/skills/）：可带 package.json 等构建描述，
        # 但它是交付下游 Agent 的技能，不是业务代码单元 —— 不得被建议迁入 code/frontend|backend。
        if d != root and d.relative_to(root).parts[:2] == ("code", "skills"):
            return
        if any((d / f).is_file() for f in ENTRY_FILES):
            units.append(d)
            return  # 单元内部（多模块）不再下钻
        try:
            children = sorted(x for x in d.iterdir() if x.is_dir())
        except OSError:
            return
        for c in children:
            visit(c, depth + 1)

    visit(root, 0)
    out = []
    for u in units:
        rel = "." if u == root else u.relative_to(root).as_posix()
        side = _side(u)
        parts = rel.split("/")
        compliant = len(parts) == 3 and parts[0] == "code" and parts[1] in ("frontend", "backend")
        item = {"path": rel, "side": side, "compliant": compliant}
        hints = name_hints(u, side)
        if hints:
            item["name_hints"] = hints
        if not compliant:
            name = project if rel == "." else u.name
            if side in ("frontend", "backend"):
                if rel == "." or name in ("frontend", "backend", "code"):
                    name = f"{project}-{'web' if side == 'frontend' else 'server'}"
                if hints:
                    # 访问 URL 前缀 / 应用名优先于仓库名派生（约定 18）；仍只是建议，须经用户确认门
                    name = hints[0]["value"]
                    item["name_source"] = hints[0]["source"]
                target = f"code/{side}/{name}"
                item["suggested"] = target
                item["command"] = (None if rel == "." else f"mkdir -p code/{side} && git mv {rel} {target}")
            item["note"] = ("根目录即代码单元：建议保持原位，在 memory/techContext.md「项目代码结构」写明实际路径"
                            if rel == "." else "可保持原位（在 memory/techContext.md 记录实际路径），或确认后按建议迁入")
        out.append(item)
    return out


def has_code(root: Path) -> bool:
    if detect_code_units(root):
        return True
    for name in ("code", "src", "app", "lib"):
        d = root / name
        if d.is_dir() and any(p.is_file() and p.name != ".gitkeep" for p in d.rglob("*")):
            return True
    for p in root.iterdir():
        if p.is_file() and p.suffix in SOURCE_SUFFIX:
            return True
    return False


# ── docs 非标准目录 ─────────────────────────────────────────────────────────
def _doc_file_suggestion(name: str, version: str):
    for label, pattern, target in DOC_FILE_HEURISTICS:
        if pattern.search(name):
            return {"suggested": target.replace("{version}", version), "reason": label}
    return None


def scan_docs(root: Path, version: str = "{version}") -> list:
    docs = root / "docs"
    out = []
    if not docs.is_dir():
        return out
    for legacy, target in LEGACY_DOC_DIRS.items():
        if (root / legacy).exists():
            out.append({"path": legacy, "suggested": target.replace("{version}", version)})
    listed = {o["path"] for o in out}
    for child in sorted(docs.iterdir()):
        rel = f"docs/{child.name}"
        if rel in listed or child.name in STANDARD_DOC_DIRS or child.name.upper() == "README.MD":
            continue
        item = {"path": rel, "suggested": None,
                "note": "非 AIDP 标准目录：确认用途后归入 docs/ 对应分类，或保留原位"}
        if child.is_dir():
            files = []
            for f in sorted(p for p in child.rglob("*") if p.is_file() and p.suffix.lower() in DOC_TEXT_EXT):
                hint = _doc_file_suggestion(f.name, version)
                entry = {"path": f.relative_to(root).as_posix(), "suggested": hint["suggested"] if hint else None}
                if hint:
                    entry["reason"] = hint["reason"]
                    entry["command"] = f"git mv {entry['path']} {hint['suggested']}{f.name}"
                files.append(entry)
            if files:
                item["files"] = files
        out.append(item)
    return out


def scan_skill_packages(root: Path) -> list:
    """含 SKILL.md / manifest.json 的非代码单元目录（≤3 层）→ 建议落 `code/skills/`（可选落点，不强制二级分类）。"""
    root = root.resolve()
    found = {}

    def visit(d: Path, depth: int):
        if depth > 3 or d.name in SKIP_DIRS or d.name.startswith("."):
            return
        if d != root and any((d / f).is_file() for f in ENTRY_FILES):
            return                            # 代码单元内部不再下钻（单元自带的 manifest.json 多为前端资源）
        if d != root:
            marker = next((m for m in SKILL_PACKAGE_MARKERS if (d / m).is_file()), None)
            if marker:
                top = d.relative_to(root).parts[0]
                found.setdefault(top, (d.relative_to(root).as_posix(), marker))
                return
        try:
            children = sorted(x for x in d.iterdir() if x.is_dir())
        except OSError:
            return
        for c in children:
            visit(c, depth + 1)

    visit(root, 0)
    out = []
    for top, (rel, marker) in sorted(found.items()):
        if top == "code":
            if rel.split("/")[:2] == ["code", "skills"]:
                continue                       # 已在可选落点
            continue                           # code/ 下其它布局由代码单元扫描负责
        target = "code/skills" if top == "skills" else f"code/skills/{top}"
        out.append({"path": top, "marker": marker, "suggested": target,
                    "command": f"mkdir -p code && git mv {top} {target}",
                    "note": "供外部 AI 客户端调用本项目接口 / MCP 的技能包（项目特例）：可选落 code/skills/，"
                            "子目录名项目自定、不强制二级分类；保持原位也可，在 memory/techContext.md 写明"})
    return out


# ── 产品输入（PRD / 原型）───────────────────────────────────────────────────
def scan_inputs(root: Path) -> dict:
    prd, proto = [], []
    for p in sorted(root.iterdir()):
        if p.name.startswith("."):
            continue
        if p.is_file() and p.suffix.lower() in PRD_EXT and p.name.lower() not in PRD_EXCLUDE \
                and PRD_NAME.search(p.stem):
            prd.append(p.name)
        elif p.is_dir() and p.name not in SKIP_DIRS and p.name != "code" and PROTO_NAME.search(p.name):
            proto.append(p.name)
    return {"prd": prd, "prototype": proto}


def _proto_kind(d: Path) -> str:
    files = [p for p in d.rglob("*") if p.is_file()]
    mock = sum(1 for p in files if p.suffix.lower() in MOCKUP_EXT)
    return "mockup" if files and mock * 2 > len(files) else "code"


def place_inputs(root: Path, version: str, only=None, copy=False) -> list:
    """PRD → docs/requirements/{version}/产品提供/；原型目录 → docs/prototype/{version}/code|mockup/。"""
    found = scan_inputs(root)
    actions = []
    for name in found["prd"]:
        if only and name not in only:
            continue
        dst = f"docs/requirements/{version}/产品提供/{name}"
        if (root / dst).exists():
            actions.append({"src": name, "dst": dst, "op": "skip-exists"})
            continue
        actions.append({"src": name, "dst": dst, "op": L.move_path(root, name, dst, copy)})
    for name in found["prototype"]:
        if only and name not in only:
            continue
        dst = f"docs/prototype/{version}/{_proto_kind(root / name)}/{name}"
        if (root / dst).exists():
            actions.append({"src": name, "dst": dst, "op": "skip-exists"})
            continue
        actions.append({"src": name, "dst": dst, "op": L.move_path(root, name, dst, copy)})
    moved = [(a["src"], a["dst"]) for a in actions if a["op"] in ("git mv", "move")]
    if moved:                                   # 真移动才落对照表（复制 / 已存在跳过不是路径变更）
        record_moves(root, version, moved)
    return actions


# ── 旧路径 → 新路径 对照表（迁移后落盘）─────────────────────────────────────
MOVE_HEADER = ("# 路径迁移对照表\n\n"
               "> 迁移（migrate）时目录 / 文件的「旧路径 → 新路径」记录，供同步 `.gitignore`、`.dockerignore`、"
               "Dockerfile、构建脚本、CI 配置与文档链接中的路径引用。由 `migrate.py record-moves` / `place-inputs` 维护。\n\n"
               "| 旧路径 | 新路径 | 记录时间 |\n|---|---|---|\n")
MOVE_ROW_RE = re.compile(r"^\|\s*`([^`]+)`\s*\|\s*`([^`]+)`\s*\|\s*([^|]*?)\s*\|\s*$")


def move_table_path(root: Path, version: str) -> Path:
    return root / MOVE_TABLE_REL.replace("{version}", version)


def record_moves(root: Path, version: str, moves: list) -> dict:
    """把 [(旧, 新)] 并入 `docs/references/{version}/路径迁移对照表.md`（同「旧路径」覆盖、幂等）。"""
    from datetime import datetime
    path = move_table_path(root, version)
    rows = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            m = MOVE_ROW_RE.match(line)
            if m:
                rows[m.group(1)] = (m.group(2), m.group(3))
    stamp = datetime.now().strftime("%Y-%m-%d")
    for old, new in moves:
        old, new = old.strip().strip("/"), new.strip().strip("/")
        if not old or not new or old == new:
            continue
        if rows.get(old, (None,))[0] != new:
            rows[old] = (new, stamp)
    path.parent.mkdir(parents=True, exist_ok=True)
    body = MOVE_HEADER + "".join(f"| `{o}` | `{n}` | {t} |\n" for o, (n, t) in sorted(rows.items()))
    L.write_text_lf(path, body)
    return {"path": path.relative_to(root).as_posix(), "rows": len(rows)}


# ── 路径引用同步：按对照表生成「旧 → 新」替换清单（可选确定性应用）────────────────────
SYNC_SHEET_REL = "docs/references/{version}/路径引用同步清单.md"
SYNC_SKIP_DIRS = {".git", "node_modules", "dist", "build", "target", "vendor", "out", "coverage",
                  "__pycache__", ".venv", "venv", ".aidp", ".claude", ".codex", ".dsh", ".agents"}
SYNC_MAX_BYTES = 512 * 1024
SYNC_KIND_LABEL = {"ignore": "ignore 规则", "docker": "Dockerfile / compose", "script": "脚本",
                   "build": "构建描述", "ci": "CI 配置", "doc": "文档"}
# 单段路径（`server`、`web`）在脚本 / CI 里只有出现在这些上下文才算路径引用，避免改到普通英文单词
_BARE_CONTEXT = re.compile(r"(?:\bcd|\bpushd|--prefix|--dir|--cwd|--workdir|--chdir|-C|-f|WORKDIR|COPY|ADD|"
                           r"working-directory:|context:|path:|dockerfile:)[= ]+\S*$|[=:]\s*[\"']?$")


def move_rows(root: Path, version: str) -> list:
    path = move_table_path(root, version)
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        m = MOVE_ROW_RE.match(line)
        if m:
            rows.append((m.group(1), m.group(2)))
    return rows


def _sync_kind(rel: str):
    name = rel.rsplit("/", 1)[-1]
    low = name.lower()
    if name in (".gitignore", ".dockerignore"):
        return "ignore"
    if low.startswith(("dockerfile", "containerfile")) or low.endswith(".dockerfile") \
            or re.match(r"^(docker-)?compose[^/]*\.ya?ml$", low) or re.match(r"^docker-compose[^/]*\.ya?ml$", low):
        return "docker"
    if low.endswith((".sh", ".bash", ".bat", ".cmd", ".ps1", ".mk")) or name == "Makefile":
        return "script"
    if name in ("pom.xml", "build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts",
                "package.json", "pnpm-workspace.yaml", "lerna.json"):
        return "build"
    if (rel.startswith(".github/workflows/") and low.endswith((".yml", ".yaml"))) \
            or name == ".gitlab-ci.yml" or low.startswith("jenkinsfile"):
        return "ci"
    if low.endswith(".md"):
        return "doc"
    return None


def _sync_files(root: Path, skip_rels: set):
    for dirpath, dirnames, filenames in __import__("os").walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SYNC_SKIP_DIRS and not d.startswith(".aidp-backup-"))
        for fn in sorted(filenames):
            full = Path(dirpath) / fn
            rel = full.relative_to(root).as_posix()
            kind = _sync_kind(rel)
            if not kind or rel in skip_rels or rel.startswith("docs/init/"):
                continue
            if re.match(r"^docs/references/[^/]+/路径(迁移对照表|引用同步清单)\.md$", rel):
                continue
            try:
                if full.stat().st_size > SYNC_MAX_BYTES:
                    continue
                text = full.read_bytes().decode("utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            yield rel, kind, text


def _line_matches(line: str, kind: str, pattern, news: dict) -> list:
    """一行内的路径引用 → [(start, end, old, lead, applicable)]；单段路径与文档正文按保守规则过滤。"""
    out = []
    stripped = line.lstrip()
    if kind == "ignore" and stripped.startswith("#"):
        return out
    for m in pattern.finditer(line):
        old, lead = m.group("p"), m.group("lead") or ""
        start, end = m.start(), m.end()
        nxt = line[end:end + 1]
        if kind == "doc":
            before = line[:start]
            if before.endswith("](") or before.endswith("](<"):
                out.append((start, end, old, lead, True))
            elif before.endswith("`"):
                out.append((start, end, old, lead, False))
            continue
        if kind != "ignore" and "/" not in old and nxt != "/" and not _BARE_CONTEXT.search(line[:start]):
            continue
        out.append((start, end, old, lead, True))
    return out


def sync_paths(root: Path, version: str, apply: bool = False) -> dict:
    """按 `路径迁移对照表` 扫描引用旧路径的文件，生成替换清单；`apply` 时只做确定性替换。

    · 清单 `docs/references/{version}/路径引用同步清单.md` **先于任何改写落盘**，应用后再刷新状态；
    · 应用范围：ignore / docker / script / build / ci 里的路径引用，及 markdown 链接目标 `](旧路径…)`；
      文档里的行内反引号引用与正文只列「待人工」，不改；
    · 对照表与清单文件自身不参与扫描；同一旧路径在多处命中逐处记录，重复应用幂等。
    """
    rows = [(o, n) for o, n in move_rows(root, version) if o and n and o != n]
    if not rows:
        return {"rows": 0, "entries": [], "applied": False, "sheet": None}
    news = {o: n for o, n in rows}
    alt = "|".join(re.escape(o) for o in sorted(news, key=len, reverse=True))
    pattern = re.compile(r"(?<![\w.\-/])(?P<lead>\.?/)?(?P<p>" + alt + r")(?![\w\-]|\.\w)")
    entries, edits = [], {}
    for rel, kind, text in _sync_files(root, set()):
        lines = text.split("\n")
        for i, line in enumerate(lines, 1):
            for start, end, old, lead, ok in _line_matches(line, kind, pattern, news):
                entries.append({"file": rel, "line": i, "old": old, "new": news[old], "kind": kind,
                                "status": "pending" if ok else "manual", "text": line.strip()[:100]})
                if ok:
                    edits.setdefault(rel, []).append((i, start, end, lead, news[old]))
    sheet_path = root / SYNC_SHEET_REL.replace("{version}", version)
    previous = _read_sheet_applied(sheet_path)
    if entries or previous:
        _write_sheet(sheet_path, version, entries, previous)
    if apply and edits:
        for rel, items in edits.items():
            full = root / rel
            raw = full.read_bytes().decode("utf-8")
            lines = raw.split("\n")
            for i, start, end, lead, new in sorted(items, key=lambda t: (t[0], -t[1])):
                lines[i - 1] = lines[i - 1][:start] + lead + new + lines[i - 1][end:]
            full.write_bytes("\n".join(lines).encode("utf-8"))
        for e in entries:
            if e["status"] == "pending":
                e["status"] = "applied"
        _write_sheet(sheet_path, version, entries, previous)
    return {"rows": len(rows), "entries": entries, "applied": bool(apply and edits),
            "sheet": sheet_path.relative_to(root).as_posix() if sheet_path.is_file() else None}


SHEET_ROW_RE = re.compile(r"^\|\s*`([^`]+)`\s*\|\s*(\d+)\s*\|\s*`([^`]+)`\s*\|\s*`([^`]+)`\s*\|\s*([^|]*?)\s*\|\s*([^|]*?)\s*\|\s*$")
_STATUS_LABEL = {"pending": "待应用", "manual": "待人工", "applied": "已应用"}


def _read_sheet_applied(path: Path) -> list:
    if not path.is_file():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        m = SHEET_ROW_RE.match(line)
        if m and m.group(6) == "已应用":
            out.append({"file": m.group(1), "line": int(m.group(2)), "old": m.group(3), "new": m.group(4),
                        "kind": m.group(5), "status": "applied"})
    return out


def _write_sheet(path: Path, version: str, entries: list, previous: list):
    keys = {(e["file"], e["old"], e["new"]) for e in entries if e["status"] == "applied"}
    kept = [p for p in previous if (p["file"], p["old"], p["new"]) not in keys
            and not any(e["file"] == p["file"] and e["old"] == p["old"] for e in entries)]
    body = ("# 路径引用同步清单\n\n"
            f"> 依据 `docs/references/{version}/路径迁移对照表.md` 生成：哪些文件还引用着旧路径。由 `migrate.py sync-paths` 维护；"
            "「已应用」= 已按对照表确定性替换；「待应用」= 可用 `--apply` 替换；「待人工」= 文档里的行内引用，需人判断是否同步。\n\n"
            "| 文件 | 行 | 旧路径 | 新路径 | 类型 | 状态 |\n|---|---|---|---|---|---|\n")
    for e in list(entries) + kept:
        body += (f"| `{e['file']}` | {e['line']} | `{e['old']}` | `{e['new']}` | "
                 f"{e['kind']} | {_STATUS_LABEL[e['status']]} |\n")
    path.parent.mkdir(parents=True, exist_ok=True)
    L.write_text_lf(path, body)


def path_map_preview(root: Path, version: str, project: str = "") -> list:
    """扫描结果里全部「旧路径 → 建议新路径」（迁移前的预览，供确认门与迁移后落盘共用）。"""
    rows = []
    for u in detect_code_units(root, project):
        if u.get("suggested") and u["path"] != ".":
            rows.append({"old": u["path"], "new": u["suggested"], "kind": "code"})
    for d in scan_docs(root, version):
        if d.get("suggested"):
            rows.append({"old": d["path"], "new": d["suggested"].rstrip("/"), "kind": "docs"})
        for f in d.get("files", []):
            if f.get("suggested"):
                rows.append({"old": f["path"], "new": f["suggested"] + Path(f["path"]).name, "kind": "docs-file"})
    for sp in scan_skill_packages(root):
        rows.append({"old": sp["path"], "new": sp["suggested"], "kind": "skills"})
    return rows


# ── 记忆文件：保全已有用户内容 ──────────────────────────────────────────────
def _demote_headings(text: str, levels: int = 2) -> str:
    out, fence = [], False
    for ln in text.splitlines():
        if ln.lstrip().startswith("```"):
            fence = not fence
        m = re.match(r"^(#{1,6})(\s.*)$", ln)
        if m and not fence:
            ln = "#" * min(6, len(m.group(1)) + levels) + m.group(2)
        out.append(ln)
    return "\n".join(out)


def merge_custom(rendered_tpl: str, bodies: dict) -> str:
    """把已有记忆文件正文并入模板「项目自定义」段（标题降两级，逐来源分节，原文一字不删）。"""
    chunks = []
    for name in ("CLAUDE.md", "AGENTS.md"):
        body = bodies.get(name, "")
        if not body.strip():
            continue
        existing_custom = L.custom_section(body) if L.looks_like_aidp_body(body) else ""
        content = existing_custom.strip() if existing_custom.strip() else body.strip()
        chunks.append(f"### 原 {name} 内容\n\n{_demote_headings(content)}\n")
    if not chunks:
        return rendered_tpl
    return rendered_tpl.rstrip("\n") + "\n\n" + "\n".join(chunks)


_IMPORT_LINE_RE = re.compile(r"^@\.?/?AGENTS\.md$")


def _custom_payload(name: str, body: str) -> str:
    """另一份记忆文件里值得保全的项目内容：AIDP 形态取「项目自定义」段，否则取全文；去掉 `@AGENTS.md` 导入行与 HTML 注释。"""
    content = L.custom_section(body) if L.looks_like_aidp_body(body) else body
    content = re.sub(r"<!--.*?-->", "", content, flags=re.S)
    lines = [ln for ln in content.splitlines() if not _IMPORT_LINE_RE.match(ln.strip())]
    return "\n".join(lines).strip()


def merge_other_into_custom(primary: str, other_name: str, other_body: str):
    """把「另一份」记忆文件的非重复项目内容并入主正文的「项目自定义」段末尾（原文一字不删，标题降两级）。

    返回 (合并后的主正文, 是否有新增)。另一份的内容已逐行出现在主正文中（含已并入过的同名分节）→ 不重复追加，
    所以重复运行幂等。主正文无「项目自定义」段时补建该标题。
    """
    content = _custom_payload(other_name, other_body)
    if not content:
        return primary, False
    have = {ln.strip() for ln in primary.splitlines() if ln.strip()}
    # 纯标题行不带信息：只有标题不同（或只剩标题）不算新增内容
    significant = [ln.strip() for ln in content.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    if all(ln in have for ln in significant):
        return primary, False
    chunk = f"### 原 {other_name} 内容\n\n{_demote_headings(content)}\n"
    out = primary.rstrip("\n") + "\n"
    if "\n" + L.CUSTOM_HEADING not in "\n" + out:
        out += "\n" + L.CUSTOM_HEADING + "\n"
    return out + "\n" + chunk, True


# ── CLI ─────────────────────────────────────────────────────────────────────
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="AIDP 项目扫描与已有内容保全")
    sub = ap.add_subparsers(dest="cmd")
    s1 = sub.add_parser("scan")
    s1.add_argument("root")
    s1.add_argument("--version", default="{version}")
    s1.add_argument("--json", action="store_true")
    s3 = sub.add_parser("record-moves")
    s3.add_argument("root")
    s3.add_argument("--version", required=True)
    s3.add_argument("--move", action="append", default=[], metavar="旧路径=新路径",
                    help="一条已执行的移动，可重复；写入 docs/references/{version}/路径迁移对照表.md")
    s3.add_argument("--json", action="store_true")
    s4 = sub.add_parser("sync-paths")
    s4.add_argument("root")
    s4.add_argument("--version", required=True)
    s4.add_argument("--apply", action="store_true",
                    help="对清单里「待应用」项做确定性替换（文档行内引用不改）；缺省只生成清单")
    s4.add_argument("--json", action="store_true")
    s2 = sub.add_parser("place-inputs")
    s2.add_argument("root")
    s2.add_argument("--version", required=True)
    s2.add_argument("--only", default="", help="逗号分隔的根目录文件/目录名；缺省全部")
    s2.add_argument("--copy", action="store_true", help="复制而非移动")
    s2.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_usage(sys.stderr)
        return 2
    root = Path(a.root).resolve()
    if not root.is_dir():
        print(f"项目根不存在：{root}", file=sys.stderr)
        return 2
    if a.cmd == "scan":
        data = {"code_units": detect_code_units(root), "docs": scan_docs(root, a.version),
                "skill_packages": scan_skill_packages(root), "path_map": path_map_preview(root, a.version),
                "inputs": scan_inputs(root), "memory_files": sorted(L.memory_bodies(root))}
        print(json.dumps(data, ensure_ascii=False, indent=2) if a.json else json.dumps(data, ensure_ascii=False))
        return 0
    if not L.VERSION_RE.match(a.version):
        print(f"版本号格式应为 V0.1.0：{a.version}", file=sys.stderr)
        return 2
    if a.cmd == "record-moves":
        pairs = []
        for item in a.move:
            old, sep, new = item.partition("=")
            if not sep or not old.strip() or not new.strip():
                print(f"--move 须为 旧路径=新路径：{item}", file=sys.stderr)
                return 2
            pairs.append((old, new))
        res = record_moves(root, a.version, pairs)
        print(json.dumps(res, ensure_ascii=False) if a.json else f"已记录 {res['rows']} 条 → {res['path']}")
        return 0
    if a.cmd == "sync-paths":
        if not move_table_path(root, a.version).is_file():
            print(f"缺对照表 {MOVE_TABLE_REL.replace('{version}', a.version)}；先跑 record-moves 记录已执行的移动", file=sys.stderr)
            return 2
        res = sync_paths(root, a.version, a.apply)
        if a.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            todo = [e for e in res["entries"] if e["status"] != "applied"]
            print(f"对照表 {res['rows']} 条；引用旧路径 {len(res['entries'])} 处"
                  f"（{'已应用' if res['applied'] else '未改文件'}，待处理 {len(todo)}）" +
                  (f" → {res['sheet']}" if res["sheet"] else ""))
            for e in res["entries"]:
                print(f"  [{_STATUS_LABEL[e['status']]}] {e['file']}:{e['line']} {e['old']} → {e['new']}")
        return 0
    only = {x.strip() for x in a.only.split(",") if x.strip()} or None
    acts = place_inputs(root, a.version, only, a.copy)
    if a.json:
        print(json.dumps({"actions": acts}, ensure_ascii=False, indent=2))
    else:
        for x in acts:
            print(f"  {x['op']:8} {x['src']} → {x['dst']}")
        if not acts:
            print("未检测到项目根的 PRD / 原型输入")
    return 0


if __name__ == "__main__":
    sys.exit(main())
