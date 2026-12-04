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
import ast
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
CLIENT = re.compile(r"\b(?:MinioClient|MinIOClient|AmazonS3\w*|S3(?:Async)?Client|OSSClient\w*|OSS|oss2|Minio)\b|"
                    r"\b(?:from|import)\s+minio\b|\bimport\s+com\.aliyun\.oss\b")
SDK_IMPORT = re.compile(r"(?:\bfrom\s*|\brequire\s*\(\s*|\bimport\s*)['\"]"
                        r"(?:minio|ali-oss|@aws-sdk/client-s3|aws-sdk(?:/clients/s3)?)['\"]|"
                        r"['\"]github\.com/(?:minio/minio-go[^'\"]*|aws/aws-sdk-go[^'\"]*/service/s3|"
                        r"aliyun/aliyun-oss-go-sdk[^'\"]*)['\"]")
WRITE = re.compile(r"(?:\.|::)\s*(?:putObject(?:Async|WithContext)?|PutObject(?:Async|WithContext)?|put_object|"
                   r"fput_object|fPutObject|FPutObject|upload_file(?:obj)?|uploadFile|uploadObject|upload|Upload|"
                   r"appendObject|multipartUpload|uploadPart|putStream|putBuffer)\s*\(|\bnew\s+PutObjectCommand\s*\(")
ENSURE = re.compile(r"\b(?:bucketExists|BucketExists|bucket_exists|doesBucketExist\w*|headBucket|HeadBucket|head_bucket|"
                    r"makeBucket|MakeBucket|make_bucket|createBucket|CreateBucket|create_bucket|putBucket|put_bucket|"
                    r"ensureBucket\w*|ensure_bucket\w*|checkBucket\w*|check_bucket\w*|"
                    r"HeadBucketCommand|CreateBucketCommand)\s*\(")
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


def _visible_imports(code, nc):
    """模块字面量可作为导入证据，但 import/from/require 本身必须在代码里。"""
    for match in SDK_IMPORT.finditer(nc):
        if code[match.start():match.end()].strip():
            yield match.group()
        elif "github.com/" in match.group() and re.search(
                r"\bimport\s*(?:\([^)]*)?$", code[:match.start()]):
            yield match.group()  # Go 的 import 单行/分组声明。


def _class_ranges(code, text, python):
    """只划分类作用域，避免同文件其它类的初始化让本类静默通过；不构造调用图。"""
    if python:
        try:
            tree = ast.parse(text)
        except SyntaxError:
            return []
        offsets = [0]
        for line in text.splitlines(keepends=True):
            offsets.append(offsets[-1] + len(line))
        return [(offsets[node.lineno - 1], offsets[node.end_lineno])
                for node in ast.walk(tree) if isinstance(node, ast.ClassDef)]
    ranges = []
    for match in re.finditer(r"\b(?:class|record|object)\s+\w+[^;{}]*\{", code):
        start = match.end() - 1
        depth = 0
        for index in range(start, len(code)):
            if code[index] == "{":
                depth += 1
            elif code[index] == "}":
                depth -= 1
                if depth == 0:
                    ranges.append((start, index + 1))
                    break
    return ranges


def _is_confirmation_call(code, match):
    """声明名不是调用；即使名字叫 ensureBucket，也不能给没调用它的写路径抵扣。"""
    prefix = code[:match.start()]
    if re.search(r"\b(?:def|fun|function|void|boolean|bool)\s+$", prefix):
        return False
    depth = 1
    for index in range(match.end(), len(code)):
        if code[index] == "(":
            depth += 1
        elif code[index] == ")":
            depth -= 1
            if depth == 0:
                suffix = code[index + 1:]
                # TypeScript 方法的返回类型夹在右括号与函数体/声明分号之间。
                # 排除调用表达式中的括号，避免把三元表达式的另一分支当作类型。
                if re.match(r"\s*:\s*[^{};()\n]+[{};]", suffix):
                    return False
                return not re.match(r"\s*(?:throws\s+[^{};]+)?\{", suffix)
    return False


def code_findings(rel, text, level):
    """类内保守采样；跨类与其它文件的初始化不能抵扣本类写入。"""
    code, nc, _ = lexical(text, python=rel.endswith(".py"))
    imports = list(_visible_imports(code, nc))
    boto = re.search(r"\bboto3\b", code) and any(
        code[m.start():m.start() + 6].strip() for m in
        re.finditer(r"\b(?:client|resource)\s*\(\s*['\"]s3['\"]", nc))
    if not (CLIENT.search(code) or imports or boto):
        return []
    writes = list(WRITE.finditer(code))
    if re.search(r"\boss2\b|\bOSS(?:Client\w*)?\b", code) or any("ali-oss" in item for item in imports):
        writes += list(re.finditer(r"\.\s*(?:put|put_object_from_file)\s*\(", code))
    ranges = _class_ranges(code, text, rel.endswith(".py"))

    def owner(offset):
        matches = [span for span in ranges if span[0] <= offset < span[1]]
        return min(matches, key=lambda span: span[1] - span[0]) if matches else None

    confirmed = {owner(m.start()) for m in ENSURE.finditer(code) if _is_confirmation_call(code, m)}
    findings, seen = [], set()
    for write in sorted(writes, key=lambda match: match.start()):
        scope = owner(write.start())
        if scope in confirmed or scope in seen:
            continue
        seen.add(scope)
        findings.append({"rule": "O1", "level": level, "file": rel, "line": code.count("\n", 0, write.start()) + 1,
                         "message": "检测到对象存储写调用，本类/模块未见建桶/确认调用；跨类封装或启动初始化需人工核查，不能据此断言缺陷。"})
    return findings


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
    """复用上游 O2~O4；O1 暂留本仓类作用域/真实调用校验，避免已证实的假绿。

    上游 O1 尚把同文件另一类和方法声明当确认调用；不能删掉既有保护。
    配置只由 aidp_config 读取；业务配置和 SKILL 自行遍历不覆盖项目策略。
    文案 O2 保持旧输出键，新增发现以 SKILL: 前缀消歧。
    """
    lang = checker.LANG_BY_SUFFIX[Path(rel).suffix.lower()]
    _client, findings = checker.analyze_file(rel, text, lang, disabled)
    return [dict(item, rule="SKILL:" + item["rule"], source="scan_object_storage_bucket.py")
            for item in findings if item["rule"] != "O1"]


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
            findings.extend((code_findings if kind == "code" else document_findings)(rel, text, level))
            if kind == "code" and checker is not None:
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
