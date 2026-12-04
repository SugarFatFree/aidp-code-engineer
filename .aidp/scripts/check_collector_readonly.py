#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""check_collector_readonly.py — 基线采集器「只读断言」（约定 37.6 / 《基线采集器生成规约》§2.2）。

采集器由 Agent 按项目探测结果**生成**（`scripts/baseline/`，不进运行包），契约是**全程只读**：
数据库语句白名单仅限 `SELECT`，配置中心请求仅限 `GET`。本脚本在采集器**连真实环境之前**对其源码做静态断言：

  · 数据库写语句：INSERT / UPDATE / DELETE / MERGE / REPLACE INTO / DDL（CREATE|ALTER|DROP|TRUNCATE）/
    GRANT / REVOKE / EXECUTE IMMEDIATE / CALL / COMMIT / ROLLBACK / `SELECT … FOR UPDATE`；
  · 写请求：`requests|httpx|axios|session|client.post|put|delete|patch`、`method="POST"`、`curl -X POST|-d|--data`、
    `HttpPost|HttpPut|HttpDelete|HttpPatch`、`publishConfig|removeConfig|deleteConfig|setConfig`；
  · 警告（不改退出码）：疑似硬编码口令、未见输出打码痕迹（mask / redact / `***`）、没有任何 SELECT / GET 读取证据。

⚠️ 这是**静态**断言：证明「源码里没有写操作」，不连库、不执行；注释行（`#` `//` `--` `*`）不计。
动态拼接出来的写语句（字符串拼接 / 反射）不在能力内——采集器应保持语句字面可见，正是规约要求的写法。

用法：
    python3 AIDP_HOME/scripts/check_collector_readonly.py [--root .] [--dir scripts/baseline] [--json] [文件…]
退出码：0 = 无写操作；1 = 有写语句 / 写请求；2 = 参数或目录错误。
"""
import argparse
import json
import os
import re
import sys

from sensitive_mask import mask_text

DEFAULT_DIR = "scripts/baseline"
SOURCE_EXT = {".py", ".js", ".mjs", ".cjs", ".ts", ".java", ".groovy", ".kt", ".go", ".sh", ".bash", ".sql",
              ".rb", ".php", ".cs", ".ps1"}
SKIP_DIRS = {"out", "node_modules", "__pycache__", ".git", "target", "dist", "build"}

SQL_WRITE = (
    (re.compile(r"\bINSERT\s+(?:INTO|OVERWRITE)\b", re.I), "INSERT"),
    (re.compile(r"\bUPDATE\s+[\w.\"`\[\]]+\s+SET\b", re.I), "UPDATE"),
    (re.compile(r"\bDELETE\s+FROM\b", re.I), "DELETE"),
    (re.compile(r"\b(?:MERGE|REPLACE)\s+INTO\b", re.I), "MERGE/REPLACE INTO"),
    (re.compile(r"\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:TABLE|INDEX|VIEW|USER|DATABASE|SCHEMA|SEQUENCE|PROCEDURE|"
                r"FUNCTION|TRIGGER|ROLE)\b", re.I), "CREATE"),
    (re.compile(r"\bALTER\s+(?:TABLE|USER|SESSION|SYSTEM|DATABASE|INDEX|SEQUENCE)\b", re.I), "ALTER"),
    (re.compile(r"\bDROP\s+(?:TABLE|INDEX|VIEW|USER|DATABASE|SCHEMA|SEQUENCE|PROCEDURE|FUNCTION|TRIGGER|ROLE)\b",
                re.I), "DROP"),
    (re.compile(r"\bTRUNCATE\s+(?:TABLE\s+)?[\w.\"`]+", re.I), "TRUNCATE"),
    (re.compile(r"\b(?:GRANT|REVOKE)\s+[\w\s,]+\s+(?:ON|TO|FROM)\b", re.I), "GRANT/REVOKE"),
    (re.compile(r"\bEXECUTE\s+IMMEDIATE\b", re.I), "EXECUTE IMMEDIATE"),
    (re.compile(r"\bCALL\s+[\w.]+\s*\("), "CALL（存储过程）"),
    (re.compile(r"['\"]\s*(?:COMMIT|ROLLBACK)\s*['\"]", re.I), "COMMIT/ROLLBACK"),
    (re.compile(r"\bSELECT\b[^;\n]*\bFOR\s+UPDATE\b", re.I), "SELECT … FOR UPDATE（加锁）"),
)
HTTP_WRITE = (
    (re.compile(r"\b(?:requests|httpx|session|client|http|axios|rest|restTemplate|webClient)\s*\.\s*"
                r"(?:post|put|delete|patch|postForObject|postForEntity|postForm)\b", re.I), "HTTP 写方法调用"),
    (re.compile(r"\bmethod\s*[=:]\s*['\"](?:POST|PUT|DELETE|PATCH)['\"]", re.I), "method=POST/PUT/DELETE/PATCH"),
    (re.compile(r"\bNewRequest\(\s*\"(?:POST|PUT|DELETE|PATCH)\"", re.I), "NewRequest(写方法)"),
    (re.compile(r"-X\s*['\"]?(?:POST|PUT|DELETE|PATCH)\b"), "curl -X 写方法"),
    (re.compile(r"\bcurl\b[^\n]*\s(?:-d|--data(?:-raw|-binary|-urlencode)?|-F|--form|-T|--upload-file)\b"),
     "curl 带请求体 / 上传"),
    (re.compile(r"\bHttp(?:Post|Put|Delete|Patch)\b|HttpMethod\.(?:POST|PUT|DELETE|PATCH)\b"), "Http 写方法类"),
    (re.compile(r"\.(?:Post|PostForm)\(\s*[\"']?http", re.I), "http.Post"),
    (re.compile(r"\b(?:publishConfig|removeConfig|deleteConfig|setConfig|putConfig|updateConfig)\b"), "配置中心写接口"),
)
HARDCODED_SECRET_RE = re.compile(
    r"(?i)\b(?:password|passwd|pwd|secret|token)\w*\s*[=:]\s*['\"](?![^'\"]*\$\{)(?!\s*['\"])[^'\"\s]{6,}['\"]")
MASK_RE = re.compile(
    r"(?i)\b(?:mask|redact|sanitiz|obfuscat)\w*|\*\*\*"
    r"|sensitive_mask|make_masker")
READ_RE = re.compile(r"(?i)\bSELECT\b[^;\n]*\bFROM\b|['\"]GET['\"]|\.get\(|\bcurl\b(?![^\n]*-X)|\bGET\s+/|HttpGet\b|fetch\(")
COMMENT_PREFIX = ("#", "//", "--", "*", "/*")


def _strip_comment(line):
    stripped = line.lstrip()
    return "" if stripped.startswith(COMMENT_PREFIX) else line


def _mask(text):
    return mask_text(text.strip())[:120]


def scan_file(path):
    """→ (violations, warnings, read_hits, mask_hits)"""
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            lines = handle.read().splitlines()
    except OSError as exc:
        return [{"file": path, "line": 0, "kind": "读取失败", "text": str(exc)}], [], 0, 0
    violations, warnings, reads, masks = [], [], 0, 0
    in_block = False
    for number, raw in enumerate(lines, 1):
        line = raw
        if in_block:
            if "*/" in line:
                in_block = False
            continue
        if line.lstrip().startswith("/*") and "*/" not in line:
            in_block = True
            continue
        line = _strip_comment(line)
        if not line.strip():
            continue
        for pattern, label in SQL_WRITE:
            if pattern.search(line):
                violations.append({"file": path, "line": number, "kind": f"数据库写语句：{label}", "text": _mask(raw)})
        for pattern, label in HTTP_WRITE:
            if pattern.search(line):
                violations.append({"file": path, "line": number, "kind": f"写请求：{label}", "text": _mask(raw)})
        if HARDCODED_SECRET_RE.search(line):
            warnings.append({"file": path, "line": number, "kind": "疑似硬编码口令 / 令牌（应取环境变量或项目配置）",
                             "text": _mask(raw)})
        reads += 1 if READ_RE.search(line) else 0
        masks += 1 if MASK_RE.search(line) else 0
    return violations, warnings, reads, masks


def collect_files(root, directory, paths):
    if paths:
        return [p if os.path.isabs(p) else os.path.join(root, p) for p in paths], None
    base = os.path.join(root, directory)
    if not os.path.isdir(base):
        return [], f"采集器目录不存在：{directory}（按《基线采集器生成规约》先生成，或用 --dir / 文件参数指定）"
    files = []
    for cur, dirs, names in os.walk(base):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith("."))
        files += [os.path.join(cur, n) for n in sorted(names) if os.path.splitext(n)[1].lower() in SOURCE_EXT]
    return files, None


def run(root=".", directory=DEFAULT_DIR, paths=()):
    root = os.path.abspath(root)
    files, error = collect_files(root, directory, list(paths))
    if error:
        return {"ok": False, "error": error, "files": 0}, 2
    violations, warnings, reads, masks = [], [], 0, 0
    for path in files:
        v, w, r, m = scan_file(path)
        for item in v + w:
            item["file"] = os.path.relpath(item["file"], root)
        violations += v
        warnings += w
        reads += r
        masks += m
    if files and not reads:
        warnings.append({"file": directory, "line": 0, "kind": "未发现任何 SELECT / GET 读取语句：采集器似乎没有采集动作", "text": ""})
    if files and not masks:
        warnings.append({"file": directory, "line": 0,
                         "kind": "未见输出打码痕迹（sensitive_mask / make_masker 调用，或 mask/redact/*** 存在性信号）：规约要求报告与日志自动打码；存在性信号不等于已按真实头尾脱敏，正确性另由验证阶段核",
                         "text": ""})
    if not files:
        warnings.append({"file": directory, "line": 0, "kind": "目录下没有可扫描的采集器源码", "text": ""})
    result = {"ok": not violations, "files": len(files), "violations": violations, "warnings": warnings,
              "read_evidence": reads}
    return result, (1 if violations else 0)


def main(argv=None):
    ap = argparse.ArgumentParser(description="基线采集器只读断言（静态）")
    ap.add_argument("--root", default=".")
    ap.add_argument("--dir", default=DEFAULT_DIR, help="采集器目录（相对 --root，默认 scripts/baseline）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-check", action="store_true",
                    help="阳性对照自检（骨架与探针登记表见 selfcheck.py）")
    ap.add_argument("paths", nargs="*", help="只扫指定文件（相对 --root 或绝对路径）；给了则忽略 --dir")
    args = ap.parse_args(argv)
    if args.self_check:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from selfcheck import run_self_check
        return run_self_check(os.path.basename(__file__), json_out=args.json)
    if not os.path.isdir(args.root):
        print(f"⛔ 目录不存在：{args.root}", file=sys.stderr)
        return 2
    result, code = run(args.root, args.dir, args.paths)
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    elif "error" in result:
        print(f"⛔ {result['error']}", file=sys.stderr)
    elif result["ok"]:
        print(f"[OK] 采集器只读断言通过（{result['files']} 个文件，{len(result['warnings'])} 条警告）")
        for w in result["warnings"]:
            print(f"  ⚠️ {w['file']}:{w['line']} {w['kind']}")
    else:
        print(f"[FAIL] 采集器含 {len(result['violations'])} 处写操作（全程只读，数据库仅 SELECT、配置中心仅 GET）：")
        for v in result["violations"]:
            print(f"  · {v['file']}:{v['line']} {v['kind']}  {v['text']}")
        print("  处置：改成只读写法后重跑；⛔ 不得带着违规采集器连接真实环境（约定 37.6）")
    return code


if __name__ == "__main__":
    sys.exit(main())
