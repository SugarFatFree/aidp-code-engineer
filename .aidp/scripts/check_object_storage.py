#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""B5 对象存储静态提示；只读，不连接存储、不创建桶。

O1：业务文件有 MinIO/S3/OSS 写调用但无确认/建桶调用，保守 WARN。
O2：文档/配置注释声称不自动建桶或要求预建桶，无同句用户来源，WARN。
开关唯一来源 aidp_config.object_storage；false 时 O1/O2 均降 INFO。
词法扫描不证明调用顺序、缓存、权限、并发或跨类封装正确；规则详见 backend.md。

python3 AIDP_HOME/scripts/check_object_storage.py --root . --json
退出 0=仅提示，1=--strict 且有 WARN，2=输入/读取失败；残缺扫描不得当通过。
--self-check 走 selfcheck.py 的双侧探针；内置 self_check 另验证关闭开关与读取失败。
"""
from pathlib import Path
import sys

_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import argparse
from functools import lru_cache
import importlib.util
import json
import os
import re
import tempfile
import aidp_config

CODE_EXTS = {".java", ".kt", ".go", ".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".cs"}
CONFIG_EXTS = {".yaml", ".yml", ".properties", ".toml", ".ini", ".conf", ".env"}
CODE_ROOTS = {"code", "src", "server", "backend", "web", "frontend", "app", "apps", "lib"}
EXCLUDED = {"node_modules", "vendor", "dist", "build", "target", "out", "coverage", "__pycache__",
            "test", "tests", "__tests__", "testing", "e2e"}
TEST_FILE = re.compile(r"^test_|^conftest\.py$|_test\.|\.(?:test|spec)\.|(?:Test|Tests|IT)\.(?:java|kt|cs)$")
USER_SOURCE = re.compile(r"〔来源[:：]\s*用户确认\s*\d{4}-\d{2}-\d{2}[^〕]*〕")
NEGATIVE = re.compile(
    r"(?:不会|不|禁止|不得|严禁|不允许)[^。\n；;]{0,12}自动(?:创建|建|初始化)[^。\n；;]{0,10}(?:桶|bucket)|"
    r"(?:桶|bucket)[^。\n；;]{0,12}(?:不|不会|禁止|不得)[^。\n；;]{0,6}自动(?:创建|建)|"
    r"(?:桶|bucket)[^。\n；;]{0,8}由[^。\n；;]{0,8}(?:提前|预先|手工|手动)(?:创建|建好)|"
    r"(?:桶|bucket)[^。\n；;]{0,16}(?:必须|需要|须)[^。\n；;]{0,10}(?:提前|预先|手工|手动)[^。\n；;]{0,8}(?:创建|建好)|"
    r"(?:必须|需要|须)[^。\n；;]{0,8}(?:提前|预先|手工|手动)[^。\n；;]{0,8}(?:创建|建好)[^。\n；;]{0,8}(?:桶|bucket)|"
    r"(?:do(?:es)?\s+not|never|must\s+not|no)\s+(?:automatically\s+create|auto[- ]create)\s+(?:the\s+)?buckets?",
    re.I)


def lexical(text, python=False, config=False):
    """按 token 剥注释/字符串，保留偏移与行号；返回代码、去注释原文、注释文本。

    字符串不会被当成调用；导入语句另在去注释文本里识别模块名。
    这不是语言解析器，正则字面量/插值表达式等复杂语法可能漏检。
    """
    comments = r"\#[^\n]*" if python or config else r"//[^\n]*|/\*[\s\S]*?\*/"
    tokens = re.compile(r'"""[\s\S]*?"""|\'\'\'[\s\S]*?\'\'\'|"(?:\\[\s\S]|[^"\\])*"|'
                        r"'(?:\\[\s\S]|[^'\\])*'|`(?:\\[\s\S]|[^`\\])*`|" + comments)
    code, nc, notes = list(text), list(text), []
    for match in tokens.finditer(text):
        segment = match.group()
        blank = ["\n" if ch == "\n" else " " for ch in segment]
        code[match.start():match.end()] = blank
        if segment.startswith(("#", "//", "/*")):
            nc[match.start():match.end()] = blank
            notes.append((text.count("\n", 0, match.start()) + 1, segment))
    return "".join(code), "".join(nc), notes


def statements(path, text):
    """文档跳过示例围栏；配置只扫描真正注释，字符串中的 # 不算注释。"""
    if path.suffix.lower() != ".md":
        _, _, notes = lexical(text, config=True)
        for no, note in notes:
            yield no, note
        if path.suffix.lower() in {".properties", ".ini", ".conf"}:
            for no, line in enumerate(text.splitlines(), 1):
                if line.lstrip().startswith(("!", ";")):
                    yield no, line
        return
    fence = None
    for no, line in enumerate(text.splitlines(), 1):
        marker = re.match(r"^\s*(`{3,}|~{3,})", line)
        if marker:
            token = marker.group(1)
            if fence is None:
                fence = token
            elif token[0] == fence[0] and len(token) >= len(fence):
                fence = None
            continue
        if fence is None:
            yield no, line


def document_findings(rel, text, level):
    findings = []
    for no, line in statements(Path(rel), text):
        # 来源只豁免所在句；不能用同文档其它位置的用户标记全局抵扣。
        for match in re.finditer(r"[^。！？!?；;]*(?:[。！？!?；;]\s*(?:〔来源[^〕]*〕)?|$)", line):
            sentence = match.group()
            if NEGATIVE.search(sentence) and not USER_SOURCE.search(sentence):
                findings.append({"rule": "O2", "level": level, "file": rel, "line": no,
                                 "message": "不自动建桶/预建桶陈述缺少显式用户来源；请核实用户选择，不能把现状写成约束。"})
    return findings


def candidates(root, errors):
    """只遍历业务目录、docs/memory 及根文件；不进入技能、依赖、测试或符号链接。"""
    def walk_error(exc):
        errors.append({"file": str(exc.filename), "error": type(exc).__name__})

    for current, dirs, files in os.walk(root, onerror=walk_error, followlinks=False):
        base = Path(current)
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in EXCLUDED
                         and not (base / d).is_symlink()
                         and (base != root or d in CODE_ROOTS | {"docs", "memory", "config"}))
        for name in sorted(files):
            path = base / name
            if path.is_symlink() or TEST_FILE.search(name):
                continue
            rel = path.relative_to(root)
            suffix = path.suffix.lower()
            business = len(rel.parts) == 1 or rel.parts[0] in CODE_ROOTS
            if suffix in CODE_EXTS and business:
                yield path, "code"
            elif suffix == ".md" or suffix in CONFIG_EXTS or name.startswith(".env"):
                yield path, "document"


@lru_cache(maxsize=1)
def _skill_checker():
    """从本运行包加载上游采集器，不从待检查项目导入代码。"""
    path = Path(__file__).resolve().parents[1] / "skills/code-verification-loop/scripts/scan_object_storage_bucket.py"
    spec = importlib.util.spec_from_file_location("_aidp_bucket_skill", path)
    if spec is None or spec.loader is None:
        raise ImportError("对象存储 SKILL 采集器不可加载")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def skill_findings(checker, rel, text, disabled):
    """复用上游 O1~O4，明确传入 aidp_config 已解析的策略，不二次降级。

    O1 保持已有输出键；SKILL:O2~O4 与本仓文案 O2 消歧。
    类/receiver 作用域、调用形态及严重度由 SKILL 统一判断。
    """
    lang = checker.LANG_BY_SUFFIX[Path(rel).suffix.lower()]
    _client, findings = checker.analyze_file(rel, text, lang, disabled)
    return [dict(item, rule=item["rule"] if item["rule"] == "O1" else "SKILL:" + item["rule"],
                 source="scan_object_storage_bucket.py") for item in findings]


def scan(root="."):
    """返回报告 dict；调用者必须检查 read_errors 与 policy.status，不能只数 findings。"""
    root = Path(root).resolve()
    policy = aidp_config.object_storage(root)
    findings, errors, scanned = [], [], 0
    level = "WARN" if policy["auto_create_bucket"] else "INFO"
    if not root.is_dir():
        errors.append({"file": str(root), "error": "扫描根目录不存在或不是目录"})
    else:
        checker = None
        try:
            checker = _skill_checker()
        except (ImportError, OSError, SyntaxError) as exc:
            errors.append({"file": "skills/code-verification-loop/scripts/scan_object_storage_bucket.py",
                           "error": type(exc).__name__})
        for path, kind in candidates(root, errors):
            rel = path.relative_to(root).as_posix()
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeError) as exc:
                errors.append({"file": rel, "error": type(exc).__name__})
                continue
            scanned += 1
            if kind == "document":
                findings.extend(document_findings(rel, text, level))
            elif checker is not None:
                findings.extend(skill_findings(checker, rel, text, not policy["auto_create_bucket"]))
    # 不输出源码/原始配置，避免把业务密钥复制进诊断日志。
    return {"policy": policy, "findings": findings, "scanned_files": scanned,
            "warn": sum(f["level"] == "WARN" for f in findings),
            "info": sum(f["level"] == "INFO" for f in findings), "read_errors": errors}


def self_check():
    """内置临时夹具阳性对照：干净→注入→关闭→真实读取失败，不依赖待登记总入口。"""
    checks = {}
    with tempfile.TemporaryDirectory(prefix="aidp-object-storage-") as tmp:
        root = Path(tmp)
        checks["clean"] = not scan(root)["findings"]
        (root / "src").mkdir()
        (root / "docs").mkdir()
        (root / "memory").mkdir()
        (root / "src/store.py").write_text("from minio import Minio\nclient.put_object(b, k, d)\n", encoding="utf-8")
        (root / "docs/storage.md").write_text("应用不自动建桶。\n", encoding="utf-8")
        positive = scan(root)
        checks["positive"] = positive["warn"] == 2 and {f["rule"] for f in positive["findings"]} == {"O1", "O2"}
        (root / "memory/aidp-config.yaml").write_text("object_storage:\n  auto_create_bucket: false\n", encoding="utf-8")
        disabled = scan(root)
        checks["disabled"] = disabled["warn"] == 0 and disabled["info"] == 2
        (root / "src/store.py").write_bytes(b"\xff")
        checks["read_failure"] = bool(scan(root)["read_errors"])
    return {"passed": all(checks.values()), "checks": checks, "registration": "selfcheck.py"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=".")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--strict", action="store_true", help="有 WARN 时退出 1；缺省仅提示")
    parser.add_argument("--self-check", action="store_true")
    args = parser.parse_args(argv)
    if args.self_check:
        from selfcheck import run_self_check
        return run_self_check(Path(__file__).name, json_out=args.json)
    result = scan(args.root)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        if result["policy"]["status"] == "invalid":
            print("[WARN] %s；按默认 true 检查" % result["policy"]["error"])
        for item in result["findings"]:
            print("[{level}] {file}:{line} {rule} {message}".format(**item))
        for error in result["read_errors"]:
            print("[ERROR] {file}: {error}".format(**error))
        print("%d WARN / %d INFO，扫描 %d 文件" % (result["warn"], result["info"], result["scanned_files"]))
    if result["read_errors"]:
        return 2
    return 1 if args.strict and (result["warn"] or result["policy"]["status"] == "invalid") else 0


if __name__ == "__main__":
    sys.exit(main())
