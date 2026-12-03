#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""version_reverse.py — `/version <V> --reverse`（反向整理历史版本文档）的确定性部件。

## 为什么需要

已有代码、没有规划期文档的项目，要给「已经发生过的版本」补一套需求 / 设计 / 计划 / 测试文档。
这类文档是**事后据代码与提交历史整理**的，和规划期产物性质不同；由 AI 写正文，但三件事不能靠 AI 自觉：

1. **版本边界**：这个版本到底涵盖哪些提交（按 tag，或按提交日期）——`window`；
2. **证据**：文档里点名的类 / 文件是否真实存在、有没有把凭据抄进文档、测试结果是否被写成「通过」——`check`；
3. **导航**：新建的历史版本目录要有导航 README，且带同一条「反向整理」标注——`nav`。

## 子命令

    window --version V [--from-tag T --to-tag T | --since YYYY-MM-DD --until YYYY-MM-DD] [--json]
        解析版本边界并列出窗口内提交。优先级：显式 tag 对 > 显式日期 > 版本自己的 tag
        （起点取更低版本的最近 tag，缺则从首个提交起）。三者都取不到 → 退出 2，要求用户给边界。
        日期按**提交日期（committer date）**，`--until` 含当天。窗口内无提交 → 退出 1。
    nav --version V [--create-dirs] [--json]
        为 docs/{requirements,design/detail,plans,testing}/{V}/ 补导航 README（带反向整理标注）；
        目录已有 `00_索引.md`（约定 15 的导航）时不铺 README，并清理本脚本此前生成的 README，
        避免「一个目录两份导航」。`--create-dirs` 同时创建缺失的版本目录。⛔ 不改已有的结构性 README。
    check --version V [--json]
        证据校验，退出 0 无 ERROR / 1 有 ERROR / 2 用法错：
          · NO_BANNER      版本文档头部缺「反向整理」标注（与 commit_gate 豁免共用同一标记）
          · RESULT_VALUE   测试文档里结果列出现「未执行 / 待确认」以外的值（反向整理不得编造执行结果）
          · MISSING_REF    文档点名的类 / 文件在仓库里不存在（缺依据应写「待确认」）
          · CREDENTIAL     文档里出现疑似真实凭据；`project.visibility=internal` 时降为 INFO

## 标注

版本文档第一段须含 `REVERSE_DOC_BANNER`（= `commit_gate.REVERSE_DOC_BANNER`）。commit_gate 的
「疑似绕过约定 22」豁免据其头部是否含「反向整理」判定；本脚本直接复用同一常量，两侧不会各写各的。
"""
import sys as _aidp_sys
from pathlib import Path as _AidpPath
_aidp_scripts = str(_AidpPath(__file__).resolve().parent)
if _aidp_scripts not in _aidp_sys.path:
    _aidp_sys.path.insert(0, _aidp_scripts)
import argparse
import datetime
import json
import os
import re
import subprocess
import sys

import aidp_config
import release_scope
from commit_gate import REVERSE_DOC_BANNER, is_reverse_organized_doc

# 版本文档所在目录（`{V}` 为版本号）。设计文档按契约落在 design/detail/{V}。
VERSION_DOC_DIRS = ("docs/requirements/{V}", "docs/design/detail/{V}", "docs/plans/{V}", "docs/testing/{V}")
NAV_MARK = "<!-- aidp-reverse-nav -->"
ALLOWED_RESULTS = {"未执行", "待确认"}
RESULT_HEADERS = ("执行结果", "测试结果", "实际结果", "结果")
CODE_EXTS = {".java", ".kt", ".kts", ".scala", ".groovy", ".py", ".ts", ".tsx", ".js", ".jsx", ".vue",
             ".go", ".rs", ".cs", ".php", ".rb", ".swift", ".dart"}
REF_EXTS = CODE_EXTS | {".xml", ".sql", ".yml", ".yaml", ".properties", ".json", ".gradle", ".sh", ".md"}
SKIP_DIRS = {".git", "node_modules", "target", "dist", "build", "out", "vendor", "__pycache__",
             ".venv", "venv", ".idea", ".vscode", ".aidp", ".claude", ".codex", ".dsh", ".agents"}
CLASS_SUFFIX = ("ServiceImpl|Service|Controller|Mapper|Repository|Dao|Entity|Dto|DTO|VO|Vo|Handler|"
                "Configuration|Config|Client|Manager|Utils|Util|Facade|Component|Filter|Interceptor|"
                "Listener|Converter|Factory|Provider|Resolver|Impl")
CLASS_RE = re.compile(r"^([A-Z][A-Za-z0-9]*(?:" + CLASS_SUFFIX + r"))(?:[.#][A-Za-z_]\w*)?(?:\(\))?$")
PATH_RE = re.compile(r"^([\w@.\-/]+?\.(?:" + "|".join(sorted(e[1:] for e in REF_EXTS)) + r"))(?::\d+(?:-\d+)?|#L\d+)?$")
BACKTICK_RE = re.compile(r"`([^`\n]+)`")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MAX_COMMITS = 500


# ── 通用 ─────────────────────────────────────────────────────────────────────
def _git(root, *args):
    try:
        p = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=60)
    except (subprocess.SubprocessError, OSError):
        return None
    return p.stdout if p.returncode == 0 else None


def _norm_version(v):
    return v if re.match(r"^V\d+(\.\d+)*$", v or "") else None


def version_dirs(root, version, only_existing=True):
    out = []
    for tpl in VERSION_DOC_DIRS:
        rel = tpl.replace("{V}", version)
        if not only_existing or os.path.isdir(os.path.join(root, rel)):
            out.append(rel)
    return out


def version_docs(root, version):
    """版本目录下全部 markdown（相对仓库根，排序）。"""
    out = []
    for rel in version_dirs(root, version):
        for dirpath, dirnames, filenames in os.walk(os.path.join(root, rel)):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
            for fn in sorted(filenames):
                if fn.lower().endswith(".md"):
                    out.append(os.path.relpath(os.path.join(dirpath, fn), root).replace(os.sep, "/"))
    return out


# ── window：版本边界 ────────────────────────────────────────────────────────
def _log(root, rev_args, limit=MAX_COMMITS + 1):
    out = _git(root, "log", f"--max-count={limit}", "--format=%H%x1f%cI%x1f%s", *rev_args)
    if out is None:
        return None
    commits = []
    for line in out.splitlines():
        parts = line.split("\x1f")
        if len(parts) == 3:
            commits.append({"sha": parts[0][:12], "date": parts[1], "subject": parts[2]})
    return commits


def resolve_window(root, version, from_tag=None, to_tag=None, since=None, until=None):
    """→ (result, error)。result 含 boundary_source / from_ref / to_ref / since / until / commits。"""
    if _git(root, "rev-parse", "--git-dir") is None:
        return None, "不是 Git 仓库，无法按提交历史确定版本边界"
    if (from_tag or to_tag) and (since or until):
        return None, "tag 边界与日期边界只能二选一"
    for label, d in (("--since", since), ("--until", until)):
        if d and not DATE_RE.match(d):
            return None, f"{label} 须为 YYYY-MM-DD：{d}"
    tags = release_scope.released_tags(root)
    names = {n for _, n in tags}
    for t in (from_tag, to_tag):
        if t and t not in names and _git(root, "rev-parse", "--verify", "--quiet", t + "^{commit}") is None:
            return None, f"tag / 引用不存在：{t}"
    cur = release_scope.parse_version(version)
    source, from_ref, to_ref = None, from_tag, to_tag
    if from_tag or to_tag:
        source = "tag"
        if not to_ref:
            return None, "给了 --from-tag 必须同时给 --to-tag"
    elif since or until:
        source = "date"
    else:
        own = [n for k, n in tags if cur and k == cur[0]]
        if not own:
            return None, (f"无法确定 {version} 的版本边界：仓库没有该版本的 tag。"
                          "请用 --from-tag/--to-tag 或 --since/--until（YYYY-MM-DD）指定")
        source, to_ref = "tag", own[-1]
        lower = [n for k, n in tags if cur and k < cur[0]]
        from_ref = lower[-1] if lower else None
    if source == "tag":
        rev = [f"{from_ref}..{to_ref}"] if from_ref else [to_ref]
        commits = _log(root, rev)
    else:
        args = []
        if since:
            args.append(f"--since={since} 00:00:00")
        if until:
            args.append(f"--until={until} 23:59:59")
        commits = _log(root, ["HEAD", *args])
    if commits is None:
        return None, "读取提交历史失败"
    truncated = len(commits) > MAX_COMMITS
    commits = commits[:MAX_COMMITS]
    res = {"version": version, "boundary_source": source, "from_ref": from_ref, "to_ref": to_ref,
           "since": since, "until": until, "commit_count": len(commits), "truncated": truncated,
           "first_commit_date": commits[-1]["date"] if commits else None,
           "last_commit_date": commits[0]["date"] if commits else None, "commits": commits,
           "date_basis": "committer-date" if source == "date" else "tag-range"}
    return res, None


# ── nav：导航 README ────────────────────────────────────────────────────────
def _nav_body(root, rel, version):
    d = os.path.join(root, rel)
    files = sorted(f for f in os.listdir(d) if f.lower().endswith(".md") and f != "README.md")
    subs = sorted(x for x in os.listdir(d) if os.path.isdir(os.path.join(d, x)) and not x.startswith("."))
    lines = [REVERSE_DOC_BANNER, "", NAV_MARK, "", f"# {version} · {rel.split('/')[1]}", "",
             f"本目录是 {version} 版本的**反向整理**文档：据代码与提交历史事后整理，不是规划期产物；"
             "用例结果一律为「未执行」，缺依据处写「待确认」。", ""]
    if files or subs:
        lines += ["## 内容", ""]
        lines += [f"- [{f}]({f})" for f in files]
        lines += [f"- `{s}/`" for s in subs]
        lines.append("")
    return "\n".join(lines)


def ensure_nav(root, version, create_dirs=False):
    created, removed, skipped, hints = [], [], [], []
    for tpl in VERSION_DOC_DIRS:
        rel = tpl.replace("{V}", version)
        d = os.path.join(root, rel)
        if not os.path.isdir(d):
            if not create_dirs:
                continue
            os.makedirs(d, exist_ok=True)
            created.append(rel + "/")
        readme = os.path.join(d, "README.md")
        has_anchor = os.path.isfile(os.path.join(d, "00_索引.md"))
        if has_anchor:
            if os.path.isfile(readme):
                with open(readme, encoding="utf-8", errors="replace") as fh:
                    if NAV_MARK in fh.read(2048):
                        os.remove(readme)
                        removed.append(rel + "/README.md")
            skipped.append(rel + "/（已有 00_索引.md，即本目录导航）")
        elif not os.path.isfile(readme):
            with open(readme, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(_nav_body(root, rel, version))
            created.append(rel + "/README.md")
        else:
            with open(readme, encoding="utf-8", errors="replace") as fh:
                mine = NAV_MARK in fh.read(2048)
            if mine:                       # 本脚本生成的导航：内容可能过期，按当前文件清单刷新
                with open(readme, "w", encoding="utf-8", newline="\n") as fh:
                    fh.write(_nav_body(root, rel, version))
            else:
                skipped.append(rel + "/README.md（已有用户 README，未改）")
        hub = os.path.join(root, os.path.dirname(rel), "README.md")
        if os.path.isfile(hub):
            with open(hub, encoding="utf-8", errors="replace") as fh:
                if version not in fh.read():
                    hints.append(f"{os.path.dirname(rel)}/README.md 未提及 {version}（结构性 README 不自动改，需要时人工补一行）")
        elif os.path.isdir(os.path.dirname(os.path.join(root, rel))):
            hints.append(f"{os.path.dirname(rel)}/ 缺导航 README（跑 scaffold 升级或按约定 19 补）")
    return {"created": created, "removed": removed, "skipped": skipped, "hints": sorted(set(hints))}


# ── check：证据校验 ─────────────────────────────────────────────────────────
class Evidence:
    """仓库内文件 / 类名的存在性索引（懒加载；类声明扫描只在有缺失时才做一次）。"""

    def __init__(self, root):
        self.root = root
        files = None
        out = _git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
        if out is not None:
            files = [f for f in out.split("\0") if f]
        if files is None:
            files = []
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
                files += [os.path.relpath(os.path.join(dirpath, fn), root).replace(os.sep, "/") for fn in filenames]
        self.files = set(files)
        self.names = {f.rsplit("/", 1)[-1] for f in files}
        self.stems = {n.rsplit(".", 1)[0] for n in self.names if os.path.splitext(n)[1] in CODE_EXTS}
        self._declared = None

    def path_exists(self, token):
        t = token.lstrip("./")
        if "/" not in t:
            return t in self.names
        return t in self.files or any(f.endswith("/" + t) for f in self.files)

    def class_exists(self, name):
        if name in self.stems:
            return True
        if self._declared is None:
            decl = set()
            pat = re.compile(r"\b(?:class|interface|object|enum|record|struct|trait|type)\s+([A-Z][A-Za-z0-9_]*)")
            n = 0
            for f in self.files:
                if os.path.splitext(f)[1] not in CODE_EXTS:
                    continue
                n += 1
                if n > 20000:
                    break
                try:
                    with open(os.path.join(self.root, f), encoding="utf-8", errors="ignore") as fh:
                        decl.update(pat.findall(fh.read(300_000)))
                except OSError:
                    continue
            self._declared = decl
        return name in self._declared


_PLACEHOLDER_RE = re.compile(
    r"^(\$\{.*\}|<.*>|\{.*\}|\*+|[xX*•·]{3,}|\.{2,}|…+|null|none|nil|true|false|待确认|未执行|示例.*|"
    r"xxx.*|your[_-].*|changeme|example.*|password|secret|token)$", re.I)
_KV_RE = re.compile(
    r"(?i)(password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|口令|密码|密钥)"
    r"[\"']?\s*[:=：]\s*[\"']?([^\s\"'`,;|)）]{4,})")
_ROW_RE = re.compile(
    r"(?i)\|\s*[^|]*(password|passwd|密码|口令|secret|token|密钥)[^|]*\|\s*`?([^|`\s]{4,})`?\s*\|")
_STRONG = (
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "AWS 访问密钥"),
    (re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"), "私钥"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"), "JWT"),
    (re.compile(r"://[^/\s:@`]+:[^/\s@`]{3,}@"), "URL 内嵌口令"),
)


def _credential_hits(line):
    hits = []
    for rx in (_KV_RE, _ROW_RE):
        for m in rx.finditer(line):
            value = m.group(2).strip("`")
            if not _PLACEHOLDER_RE.match(value):
                hits.append(f"{m.group(1)} 后跟字面值")
    for rx, label in _STRONG:
        if rx.search(line):
            hits.append(label)
    return hits


def _table_cells(line):
    s = line.strip()
    if not (s.startswith("|") and s.endswith("|")):
        return None
    return [c.strip() for c in s.strip("|").split("|")]


def check(root, version):
    findings = []
    docs = version_docs(root, version)
    ev = Evidence(root)
    vis = aidp_config.project_visibility(root)
    internal = vis["effective"] == "internal"

    def add(sev, code, rel, line, msg):
        findings.append({"severity": sev, "code": code, "file": rel, "line": line, "message": msg})

    for rel in docs:
        full = os.path.join(root, rel)
        try:
            with open(full, encoding="utf-8", errors="replace") as fh:
                lines = fh.read().split("\n")
        except OSError:
            continue
        if not is_reverse_organized_doc(root, rel):
            add("ERROR", "NO_BANNER", rel, 1, f"头部缺反向整理标注：首段须含「{REVERSE_DOC_BANNER}」")
        in_fence, result_col, in_testing = False, None, rel.startswith("docs/testing/")
        for i, line in enumerate(lines, 1):
            if line.lstrip().startswith("```"):
                in_fence = not in_fence
                continue
            cells = _table_cells(line)
            if in_testing and cells is not None:
                if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c) and any(cells):
                    continue
                heads = [k for k, c in enumerate(cells) if c in RESULT_HEADERS]
                if heads and result_col is None:
                    result_col = heads[0]
                    continue
                if result_col is not None and result_col < len(cells):
                    if cells[result_col] not in ALLOWED_RESULTS:
                        shown = cells[result_col] or "（空）"
                        add("ERROR", "RESULT_VALUE", rel, i,
                            f"测试结果列写了「{shown}」：反向整理的用例结果只能是「未执行」，缺依据写「待确认」")
            elif cells is None:
                result_col = None
            for hit in _credential_hits(line):
                msg = f"疑似真实凭据（{hit}）：改成 ${{ENV_NAME:示例值}} 或「待确认」"
                if internal:
                    add("INFO", "CREDENTIAL", rel, i, msg + "；项目性质=内部，仅提示")
                else:
                    add("ERROR", "CREDENTIAL", rel, i, msg)
            if in_fence:
                continue
            for m in BACKTICK_RE.finditer(line):
                token = m.group(1).strip()
                if any(c in token for c in "{}*<>$ ") or token.startswith(("/", "http", "~")):
                    continue
                cm, pm = CLASS_RE.match(token), PATH_RE.match(token)
                if pm:
                    if not ev.path_exists(pm.group(1)):
                        add("ERROR", "MISSING_REF", rel, i, f"引用的文件不存在：`{token}`（缺依据请写「待确认」）")
                elif cm:
                    if not ev.class_exists(cm.group(1)):
                        add("ERROR", "MISSING_REF", rel, i, f"引用的类不存在：`{token}`（缺依据请写「待确认」）")
    errors = [f for f in findings if f["severity"] == "ERROR"]
    return {"version": version, "docs_checked": len(docs), "visibility": vis["effective"],
            "errors": len(errors), "findings": findings}


# ── CLI ─────────────────────────────────────────────────────────────────────
def main(argv=None):
    ap = argparse.ArgumentParser(description="/version --reverse 的确定性部件：版本边界 / 导航 / 证据校验")
    ap.add_argument("--root", default=".")
    sub = ap.add_subparsers(dest="cmd")
    w = sub.add_parser("window")
    w.add_argument("--version", required=True)
    w.add_argument("--from-tag")
    w.add_argument("--to-tag")
    w.add_argument("--since", help="YYYY-MM-DD，按提交日期")
    w.add_argument("--until", help="YYYY-MM-DD（含当天），按提交日期")
    w.add_argument("--json", action="store_true")
    n = sub.add_parser("nav")
    n.add_argument("--version", required=True)
    n.add_argument("--create-dirs", action="store_true")
    n.add_argument("--json", action="store_true")
    c = sub.add_parser("check")
    c.add_argument("--version", required=True)
    c.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_usage(sys.stderr)
        return 2
    if not _norm_version(a.version):
        print(f"版本号格式应为 V0.1.0：{a.version}", file=sys.stderr)
        return 2
    root = os.path.abspath(a.root)
    if a.cmd == "window":
        res, err = resolve_window(root, a.version, a.from_tag, a.to_tag, a.since, a.until)
        if err:
            print(err, file=sys.stderr)
            return 2
        if a.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            span = f"{res['from_ref'] or '(起点)'}..{res['to_ref']}" if res["boundary_source"] == "tag" \
                else f"{res['since'] or '(起点)'} ~ {res['until'] or 'HEAD'}"
            print(f"{a.version} 边界（{res['boundary_source']}）：{span}，{res['commit_count']} 个提交"
                  + ("（已截断）" if res["truncated"] else ""))
            for cm in res["commits"][:20]:
                print(f"  {cm['sha']} {cm['date'][:10]} {cm['subject']}")
        if not res["commit_count"]:
            print("窗口内没有提交：无依据可整理", file=sys.stderr)
            return 1
        return 0
    if a.cmd == "nav":
        res = ensure_nav(root, a.version, a.create_dirs)
        if a.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            for key, label in (("created", "新建"), ("removed", "清理"), ("skipped", "跳过"), ("hints", "提示")):
                for item in res[key]:
                    print(f"  [{label}] {item}")
        return 0
    res = check(root, a.version)
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"{a.version}：检查 {res['docs_checked']} 份文档，项目性质 {res['visibility']}，ERROR {res['errors']}")
        for f in res["findings"]:
            print(f"  [{f['severity']}] {f['code']} {f['file']}:{f['line']} {f['message']}")
        if not res["docs_checked"]:
            print("  [INFO] 未找到该版本的文档目录（先写文档，或 nav --create-dirs 建目录）")
    return 1 if res["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
