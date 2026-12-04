#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""对象存储「自动建桶」静态采集(对应 code-verification-loop 维度 5「技术债与风险识别」的子检查)

识别使用 MinIO / S3 / OSS 等对象存储客户端的类,采集「是否有确保桶存在的调用」证据。
纯静态词法分析:不起服务、不发请求、不连对象存储。

判据(严重度走 --json 的 level 字段,不占退出码):
  O1  有写入调用(putObject / put_object / PutObject / upload ...)而整个类里没有任何
      「桶是否存在 / 建桶」调用(bucketExists / makeBucket / head_bucket / ensureBucket ...)   -> WARN
      有效策略 auto_create_bucket=false 时仅 O1 降为 INFO,O2~O4 始终独立 WARN。
  O2  出现建桶调用的类里还改桶策略 / ACL(setBucketPolicy / put_bucket_policy / public-read)   -> WARN
      (只建桶,不改桶策略,默认私有)
  O3  同一方法体内同时有读取与建桶、且无写入(读取路径不建桶)                                   -> WARN(弱判据)
  O4  建桶失败的 catch / except 里把 secret / accessKey / password 类变量写进日志               -> WARN

判据局限(登记在案,不是放宽理由):
  · Java/Kotlin/C#/JS/TS 按命名类与嵌套类隔离,Python 按缩进类隔离,Go 按 receiver 类型归组;
    有名/无名 Go receiver 同类型归组;无类区域作为 <module> 单独扫描。
    跨类/模块证据不互抵,发现项 scope 标记作用域,行号保持原文。
  · 只看类内是否出现真实调用形态,方法声明、方法引用、裸请求类型不抵扣 O1;
    AWS SDK v3 只认 send(new ...Command(...)) 直接派发,不认仅构造未派发的 Command。
    不证明可达性、执行先后、同一个桶/接收者、检查失败后的行为;未调用方法体中的实际 SDK 调用仍可计入。
    建桶封装在别的类 / 启动配置类 / 基础设施脚本里时,跨类封装需人工核。
  · 判不准是不是对象存储客户端时不报(只认明确 SDK 类型/导入/boto3 服务创建);
    导入或模块客户端可为类提供生态识别背景,不解析每个变量的类型,同生态文件里通用 upload 可能误报。
    仅有读取调用不报。跨文件 partial 类/Go receiver 不合并,匿名类、复杂泛型/参数内花括号、动态别名、
    反射、计算属性调用与完整 JS 正则/嵌套插值语法不解析,不能把零发现读成已验证运行行为。
  · 先剥注释与字符串;类型名在普通字符串内不参与识别,仅在实际导入/服务创建位置读取模块/服务名字面量。

策略:--auto-create-bucket auto|true|false,默认 auto。调用方已解析 object_storage.auto_create_bucket 时
  必须显式传 true/false;未指定才用 auto,不得自行另做一遍严重度降级。显式值优先且不读配置。
  auto 扫描根目录下 application*.yml|yaml|properties、bootstrap*、.env*、config*.json|yml|yaml|toml、
  *.toml 里,键路径归一化(去掉 - _ . 并小写)后含 objectstorage 且以 autocreatebucket 结尾、值为 false/0/no/off。
  沿用任一 false 即降级(不解析部署 profile/覆盖顺序);未发现 false 默认不降级。单文件模式不向上搜配置,
  调用方需传实际策略。auto_create_bucket_source=cli/config/default 分别表示显式值/发现关闭配置/未发现关闭配置;
  config_files 仅列实际生效的关闭配置文件,cli 时为空。

扫描范围:.java .kt .go .py .ts .tsx .js .jsx .mjs .cjs .cs;测试目录 / 测试文件默认跳过
  (src/test、tests、__tests__、*_test.*、test_*.py、*.spec.*、*.test.*、*Test(s).java|kt|cs),--include-tests 打开。
豁免目录:node_modules .git dist build target out vendor __pycache__ .idea .vscode coverage

退出码:
  0 = 通过 / 无对象存储使用(skipped: true) / 仅有 WARN 或 INFO(严重度走 --json,不占退出码)
  1 = 仅当 --strict 且存在 WARN
  2 = 入参或环境错(路径不存在、不可读、全部候选文件都读不出来),stderr 打印原因

用法:
  python scan_object_storage_bucket.py <代码目录或文件> --auto-create-bucket auto [--json] [--strict] [--include-tests]
  python scan_object_storage_bucket.py <代码目录或文件> --auto-create-bucket false --json

JSON 输出:
  {"scanned_files": N, "client_files": M, "findings": [{"rule","level","file","line","scope","method","message","hint"}],
   "warn": n, "info": n, "read_errors": [{"file","error"}], "skipped": bool,
   "auto_create_bucket_disabled": bool, "auto_create_bucket_mode": "auto|true|false",
   "auto_create_bucket_source": "cli|config|default", "config_files": [...]}
  skipped 仅在「没有任何对象存储客户端使用类且无读失败」时为 true,绝不与 findings 并存;
  read_errors 非空时结果是残缺样本,skipped 不会为 true。

仅标准库,Python 3.8+。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

# 变异测试锚点(tests/ 会把它们改回缺陷原状,断言对应正例当场失败)——勿改名、勿合并
LEX_ENABLED = True
DOWNGRADE_ON_CONFIG = True
SKIP_TESTS_BY_DEFAULT = True

LANG_BY_SUFFIX = {
    ".java": "java", ".kt": "kt", ".go": "go", ".py": "py", ".cs": "cs",
    ".ts": "js", ".tsx": "js", ".js": "js", ".jsx": "js", ".mjs": "js", ".cjs": "js",
}
EXCLUDED_DIRS = {
    "node_modules", ".git", "dist", "build", "target", "out", "vendor", "__pycache__",
    ".idea", ".vscode", "coverage", ".next", ".nuxt", ".cache",
}
TEST_DIRS = {"test", "tests", "__tests__", "__test__", "testing", "e2e"}
TEST_FILE_RES = [
    re.compile(r"^test_.*\.py$"), re.compile(r"^.*_test\.(?:py|go)$"), re.compile(r"^conftest\.py$"),
    re.compile(r"^.*\.(?:spec|test)\.(?:ts|tsx|js|jsx|mjs|cjs)$"),
    re.compile(r"^.*(?:Test|Tests|IT)\.(?:java|kt|cs)$"),
]

HINT = ("在首次写入前确保桶存在:先 bucketExists(或 head_bucket)、不存在再 makeBucket(create_bucket);"
        "进程内缓存「已确认」状态(同一进程只检查一次);只建桶,不改桶策略,默认私有;"
        "并发建桶失败后复查桶是否已存在,已存在则放行,复查仍不存在才抛出,并在日志提示"
        "「请检查账号是否有建桶权限」,日志不得输出密钥(secretKey / accessKey / password);"
        "读取路径不建桶。若项目明确不需要自动建桶,传 --auto-create-bucket false 或设 object_storage.auto_create_bucket=false(仅 O1 降为 INFO)。")


# ───────────────────────── 词法:剥注释 / 字符串 ─────────────────────────

_INTERP_RES = {
    "py": re.compile(r"\{[^{}]*\}"),
    "js": re.compile(r"\$\{[^}]*\}"),
    "kt": re.compile(r"\$\{[^}]*\}|\$[A-Za-z_]\w*"),
    "cs": re.compile(r"\{[^{}]*\}"),
}


def _blank(seg: str) -> str:
    return "".join(ch if ch == "\n" else " " for ch in seg)


def lex(text: str, lang: str) -> Tuple[str, str]:
    """返回 (nocomment, code),长度与行号都与原文一致。

    nocomment = 仅剥注释(字符串保留,用于识别 import / 's3' 之类特征);
    code      = 注释与字符串内容都剥成空白(用于找调用);插值字符串里 `{expr}` 的表达式保留,
                这样 f"... {secret_key}" 里的变量名仍可被 O4 看见。
    """
    if not LEX_ENABLED:
        return text, text
    n = len(text)
    nc = list(text)
    cd = list(text)
    i = 0
    py = lang == "py"

    def blank_range(arr, a, b):
        arr[a:b] = list(_blank(text[a:b]))

    while i < n:
        c = text[i]
        if py:
            if c == "#":
                j = text.find("\n", i)
                j = n if j < 0 else j
                blank_range(nc, i, j)
                blank_range(cd, i, j)
                i = j
                continue
        else:
            if c == "/" and i + 1 < n and text[i + 1] == "/":
                j = text.find("\n", i)
                j = n if j < 0 else j
                blank_range(nc, i, j)
                blank_range(cd, i, j)
                i = j
                continue
            if c == "/" and i + 1 < n and text[i + 1] == "*":
                j = text.find("*/", i + 2)
                j = n if j < 0 else j + 2
                blank_range(nc, i, j)
                blank_range(cd, i, j)
                i = j
                continue
        if c in "\"'`":
            if lang == "go" and c == "'":
                pass  # rune 字面量,与普通单引号字符串同样处理
            if c == "`" and lang in ("java", "py", "kt", "cs"):
                i += 1
                continue
            triple = (c in "\"'" and text.startswith(c * 3, i)
                      and (py or (c == '"' and lang in ("java", "kt", "cs"))))
            delim = c * 3 if triple else c
            raw = lang == "go" and c == "`"
            j = i + len(delim)
            while j < n:
                if not raw and text[j] == "\\":
                    j += 2
                    continue
                if text.startswith(delim, j):
                    break
                if text[j] == "\n" and not triple and c != "`":
                    break  # 未闭合的单行字符串,在行尾止损,避免吞掉后续全文
                j += 1
            j = min(j, n)
            body_a, body_b = i + len(delim), j
            end = min(j + len(delim), n) if j < n and text.startswith(delim, j) else j
            interp = None
            if lang == "py":
                k = i - 1
                prefix = ""
                while k >= 0 and text[k].isalpha() and len(prefix) < 3:
                    prefix = text[k] + prefix
                    k -= 1
                if "f" in prefix.lower():
                    interp = _INTERP_RES["py"]
            elif lang == "js" and c == "`":
                interp = _INTERP_RES["js"]
            elif lang == "kt" and c == '"':
                interp = _INTERP_RES["kt"]
            elif lang == "cs" and c == '"' and i > 0 and text[i - 1] in "$@":
                if "$" in text[max(0, i - 2):i]:
                    interp = _INTERP_RES["cs"]
            body = text[body_a:body_b]
            keep = _blank(body)
            if interp is not None:
                kl = list(keep)
                for m in interp.finditer(body):
                    kl[m.start():m.end()] = list(body[m.start():m.end()])
                keep = "".join(kl)
            cd[body_a:body_b] = list(keep)
            i = max(end, i + 1)
            continue
        i += 1
    return "".join(nc), "".join(cd)


# ───────────────────────── 客户端 / 调用特征 ─────────────────────────

CLIENT_SPECS: List[Tuple[str, "re.Pattern[str]"]] = [
    ("minio", re.compile(r"\bMinioClient\b|\bfrom\s+minio\s+import\b|^\s*import\s+minio\b|"
                         r"github\.com/minio/minio-go|['\"]minio['\"]|^\s*using\s+Minio\b|\bnew\s+Minio\.Client\b",
                         re.M)),
    ("aws", re.compile(r"\bAmazonS3(?:Client|ClientBuilder|Async\w*)?\b|\bS3(?:Async)?Client\b|\bS3Presigner\b|"
                       r"\bS3Template\b|@aws-sdk/client-s3|github\.com/aws/aws-sdk-go(?:-v2)?/service/s3|"
                       r"^\s*using\s+Amazon\.S3\b|\bnew\s+(?:AWS\.)?S3\s*\(")),
    ("aws", re.compile(r"(?:client|resource)\s*\(\s*['\"]s3['\"]")),
    ("alioss", re.compile(r"\bOSSClient(?:Builder)?\b|import\s+com\.aliyun\.oss|\bnew\s+OSS\s*\(|"
                          r"['\"]ali-oss['\"]|\boss2\b|aliyun-oss-go-sdk")),
    ("other", re.compile(r"\bCOSClient\b|\bObsClient\b")),
]
BOTO_RE = re.compile(r"\bboto3\b|\bbotocore\b")
ALIOSS_JS_RE = re.compile(r"['\"]ali-oss['\"]")

_WRITE_NAMES = (r"putObject|putObjectAsync|put_object|PutObject|PutObjectAsync|PutObjectWithContext|fPutObject|"
                r"FPutObject|f_put_object|fput_object|uploadObject|upload_object|uploadFile|upload_file|"
                r"upload_fileobj|uploadFileObj|uploadStream|upload|Upload|putFile|put_file|appendObject|"
                r"multipartUpload|putStream|putBuffer|uploadPart")
WRITE_RE = re.compile(r"(?:\.|::)\s*(?:" + _WRITE_NAMES + r")\s*\(|"
                      r"\.\s*send\s*\(\s*new\s+PutObjectCommand\s*\(")
ALIOSS_PUT_RE = re.compile(r"\.\s*put\s*\(")

_ENSURE_PREFIX = r"(?:ensure|create|init|initialize|make|prepare|check|verify|setup|assert)"
CREATE_RE = re.compile(
    r"\b(?:makeBucket|MakeBucket|make_bucket|createBucket|CreateBucket|create_bucket|putBucket|put_bucket|"
    r"CreateBucketCommand|CreateBucketRequest|MakeBucketArgs|MakeBucketOptions|"
    r"[A-Za-z_]*" + _ENSURE_PREFIX + r"[A-Za-z]*Bucket[A-Za-z_]*|"
    r"[A-Za-z_]*" + _ENSURE_PREFIX + r"_\w*bucket\w*)\b", re.I)
CHECK_RE = re.compile(
    r"\b(?:bucketExists|BucketExists|bucket_exists|doesBucketExist\w*|DoesBucketExist\w*|headBucket|HeadBucket|"
    r"head_bucket|HeadBucketCommand|HeadBucketRequest|BucketExistsArgs|getBucketInfo|getBucketStat|"
    r"isBucketExist\w*|bucketExist\w*|\w*BucketExist\w*)\b")
NOT_AN_ENSURE_SUFFIX = ("Name", "Names", "Policy", "Prefix", "Path", "Url", "Key", "Config", "Properties")
POLICY_RE = re.compile(r"\b(?:setBucketPolicy|SetBucketPolicyArgs|SetBucketPolicy|put_bucket_policy|PutBucketPolicy\w*|"
                       r"putBucketPolicy|set_bucket_policy|setBucketAcl|put_bucket_acl|PutBucketAcl\w*|"
                       r"CannedAccessControlList|PublicRead\w*|PublicReadWrite)\b")
PUBLIC_ACL_STR_RE = re.compile(r"['\"]public-read(?:-write)?['\"]")
READ_RE = re.compile(r"(?:\.|::)\s*(?:getObject|get_object|GetObject|GetObjectWithContext|fGetObject|FGetObject|"
                     r"fget_object|downloadFile|download_file|downloadObject|download|downloadStream|"
                     r"presignedGetObject|presigned_get_object|PresignedGetObject|getPresignedObjectUrl|"
                     r"generatePresignedUrl|generate_presigned_url|presign\w*|statObject|stat_object|StatObject|"
                     r"getObjectUrl|getObjectMetadata|headObject|head_object|listObjects\w*|list_objects\w*)\s*\(|"
                     r"\b(?:GetObjectArgs|GetObjectRequest|GetObjectCommand|GetObjectInput)\b")

LOG_RE = re.compile(r"\b(?:log|logger|LOG|LOGGER|Log|Logger|logging|console|slog|klog|zap|print|println|"
                    r"fmt\s*\.\s*(?:Print\w*|Errorf)|System\s*\.\s*(?:out|err)|Console)\b\s*[.(]")
SENSITIVE_RE = re.compile(r"\w*(?:secret|access_?key|password|passwd|credential)\w*", re.I)

CONTROL_HEAD_RE = re.compile(r"^\s*(?:else\b|if\b|for\b|while\b|switch\b|try\b|catch\b|finally\b|do\b|"
                             r"synchronized\b|using\b|lock\b|select\b|when\b|with\b)")
TYPE_HEAD_RE = re.compile(r"\b(?:class|interface|enum|struct|namespace|object|record)\s+\w")
NAME_CALL_RE = re.compile(r"(?<![@\w])(\w+)\s*\(")


def is_ensure_ident(m: "re.Match[str]") -> bool:
    # CREATE_RE 大小写不敏感;排除桶名/策略/配置辅助函数也须同口径(含 snake_case)。
    return not m.group(0).lower().endswith(tuple(s.lower() for s in NOT_AN_ENSURE_SUFFIX))


def is_call(code: str, m: "re.Match[str]") -> bool:
    """窄口词法调用识别:声明、方法引用、裸请求类型均不是调用;不证明可达性。"""
    tail = re.match(r"\s*\(", code[m.end():])
    if not tail:
        return False
    before = code[:m.start()]
    if m.group(0).endswith(("Command", "Request", "Args", "Options")):
        # AWS SDK v3 的真实派发,单独构造请求对象不抵扣 O1。
        return m.group(0).endswith("Command") and bool(re.search(r"\.\s*send\s*\(\s*new\s*$", before))
    if re.search(r"\b(?:def|fun|function|new)\s*$", before):
        return False
    op = m.end() + tail.end() - 1
    depth, end = 1, op + 1
    while end < len(code) and depth:
        depth += (code[end] == "(") - (code[end] == ")")
        end += 1
    after = code[end:]
    # Java/C#/JS 方法体、TS 返回类型、Kotlin 表达式体、Java throws。
    if re.match(r"\s*(?:(?:throws\s+[^;{]+|:\s*[^;{=\n]+)\s*)?(?:\{|=>)", after):
        return False
    start = max(before.rfind(";"), before.rfind("{"), before.rfind("}"), before.rfind("\n")) + 1
    prefix = before[start:].strip()
    if re.search(r"\b(?:def|fun|func|function)\b", prefix):
        return False
    if re.search(r"\.\s*$", before):
        return True
    if re.match(r"\s*:", after) and not re.match(r"(?:if|elif|while)\b", prefix):
        return False  # TypeScript 接口签名;Python 条件中的调用不是声明。
    # Java 注解是声明修饰符;不剥它会让 abstract 声明逃过返回类型判定。
    prefix = re.sub(r"@\w+(?:\.\w+)*(?:\s*\([^()]*\))?\s*", "", prefix)
    # 无方法体的接口/abstract 声明:返回类型 + 方法名。return await 等调用保留。
    if re.fullmatch(r"(?:[\w<>\[\],?.]+\s+)*[\w<>\[\],?.]+", prefix) \
            and not re.fullmatch(r"(?:return|await|yield|throw)(?:\s+await)?", prefix):
        return False
    return True


def find_idents(rx: "re.Pattern[str]", text: str) -> List["re.Match[str]"]:
    return [m for m in rx.finditer(text) if is_ensure_ident(m) and is_call(text, m)]


def import_evidence(nocomment: str, code: str) -> str:
    """只在真实 import/from/require 位置恢复模块路径字面量,不恢复任意字符串。"""
    parts = []
    for m in re.finditer(r"\b(?:from\s+|require\s*\(\s*|import\s*\(\s*|import\s+(?:(?:\w+|\.)\s+)?)"
                         r"['\"][^'\"\n]+['\"]", nocomment):
        token = re.match(r"\w+", m.group(0)).group(0)
        if code[m.start():m.start() + len(token)] == token:
            parts.append(m.group(0))
    # Go 的分组 import 只恢复其中的路径;括号必须在实际代码里。
    for m in re.finditer(r"\bimport\s*\([^)]*\)", code):
        parts.append(nocomment[m.start():m.end()])
    return "\n".join(parts)


def detect_ecosystems(nocomment: str, code: str) -> Set[str]:
    evidence = code + "\n" + import_evidence(nocomment, code)
    eco: Set[str] = set()
    for name, rx in CLIENT_SPECS:
        if rx is CLIENT_SPECS[2][1]:
            # boto3 的服务名是参数字面量,但 client/resource 本身必须是可执行代码。
            if BOTO_RE.search(code) and any(
                    code[m.start():m.start() + 6] in ("client", "resour")
                    for m in rx.finditer(nocomment)):
                eco.add(name)
        elif rx.search(evidence):
            eco.add(name)
    if ALIOSS_JS_RE.search(evidence):
        eco.add("alioss_js")
    return eco


# ───────────────────────── 方法分段 ─────────────────────────

def line_of(text: str, idx: int) -> int:
    return text.count("\n", 0, idx) + 1


def match_brace(code: str, open_idx: int) -> int:
    depth = 0
    for k in range(open_idx, len(code)):
        ch = code[k]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return k
    return len(code) - 1


def brace_blocks(code: str) -> List[Tuple[str, int, int]]:
    """返回最外层「方法形」块 [(name, body_start, body_end)]。"""
    out: List[Tuple[str, int, int]] = []
    i = 0
    n = len(code)
    last_end = -1
    while i < n:
        if code[i] != "{":
            i += 1
            continue
        hs = max(code.rfind(";", 0, i), code.rfind("{", 0, i), code.rfind("}", 0, i)) + 1
        header = code[hs:i].strip()
        method_like = False
        name = ""
        if header and "(" in header and not CONTROL_HEAD_RE.match(header) \
                and not TYPE_HEAD_RE.search(header) and not header.endswith("->"):
            names = [x for x in NAME_CALL_RE.findall(header) if x not in ("throws", "new")]
            if names:
                method_like, name = True, names[0]
        end = match_brace(code, i)
        if method_like and i > last_end:
            out.append((name, i + 1, end))
            last_end = end
            i = end + 1
        else:
            i += 1  # 进入块内继续找(类体 / 命名空间 / 控制块里的方法)
    return out


def py_blocks(code: str) -> List[Tuple[str, int, int]]:
    lines = code.split("\n")
    offs = []
    pos = 0
    for ln in lines:
        offs.append(pos)
        pos += len(ln) + 1
    out: List[Tuple[str, int, int]] = []
    i = 0
    while i < len(lines):
        m = re.match(r"^(\s*)(?:async\s+)?def\s+(\w+)", lines[i])
        if not m:
            i += 1
            continue
        indent = len(m.group(1))
        j = i + 1
        while j < len(lines):
            s = lines[j]
            if s.strip() and (len(s) - len(s.lstrip())) <= indent:
                break
            j += 1
        out.append((m.group(2), offs[i], offs[j] if j < len(lines) else len(code)))
        i = j
    return out


def method_blocks(code: str, lang: str) -> List[Tuple[str, int, int]]:
    return py_blocks(code) if lang == "py" else brace_blocks(code)


# ───────────────────────── 逐文件分析 ─────────────────────────

def stmt_span(code: str, start: int) -> str:
    end = code.find(";", start)
    nl = start
    for _ in range(3):  # 日志调用最多跨 3 行
        nl = code.find("\n", nl + 1)
        if nl < 0:
            nl = len(code)
            break
    if end < 0 or end > nl:
        end = nl
    return code[start:end]


def catch_bodies(code: str, lang: str) -> List[Tuple[int, int, int, int]]:
    """返回 [(try_start, try_end, catch_body_start, catch_body_end)]。"""
    out: List[Tuple[int, int, int, int]] = []
    if lang == "py":
        lines = code.split("\n")
        offs, pos = [], 0
        for ln in lines:
            offs.append(pos)
            pos += len(ln) + 1
        for i, ln in enumerate(lines):
            m = re.match(r"^(\s*)try\s*:", ln)
            if not m:
                continue
            ind = len(m.group(1))
            j = i + 1
            while j < len(lines) and (not lines[j].strip() or (len(lines[j]) - len(lines[j].lstrip())) > ind):
                j += 1
            try_s, try_e = offs[i], offs[j - 1] if j - 1 < len(offs) else len(code)
            while j < len(lines) and re.match(r"^" + " " * ind + r"except\b", lines[j]):
                k = j + 1
                while k < len(lines) and (not lines[k].strip() or (len(lines[k]) - len(lines[k].lstrip())) > ind):
                    k += 1
                out.append((try_s, try_e, offs[j], offs[k] if k < len(lines) else len(code)))
                j = k
        return out
    for m in re.finditer(r"\btry\s*(?:\([^{};]*\))?\s*\{", code):
        ob = m.end() - 1
        cb = match_brace(code, ob)
        pos = cb + 1
        while True:
            cm = re.match(r"\s*catch\s*(?:\([^)]*\))?\s*\{", code[pos:])
            if not cm:
                break
            co = pos + cm.end() - 1
            ce = match_brace(code, co)
            out.append((m.start(), cb, co + 1, ce))
            pos = ce + 1
    return out


def scope_views(nocomment: str, code: str, lang: str) -> List[Tuple[str, str, str]]:
    """同文件命名类隔离,嵌套类属于最内层;Go 方法按 receiver 类型归组。

    返回保留原始长度/行号的视图。无类区域为 <module>,不把其建桶调用授予类。
    不做类型解析、跨文件合并、匿名类或完整跨语言语法分析。
    """
    spans: List[Tuple[str, int, int]] = []
    if lang == "py":
        lines = code.splitlines(True)
        offsets, pos = [], 0
        for line in lines:
            offsets.append(pos)
            pos += len(line)
        for i, line in enumerate(lines):
            m = re.match(r"^(\s*)class\s+(\w+)\b", line)
            if not m:
                continue
            indent = len(m.group(1))
            j = i + 1
            while j < len(lines):
                if lines[j].strip() and len(lines[j]) - len(lines[j].lstrip()) <= indent:
                    break
                j += 1
            spans.append((m.group(2), offsets[i], offsets[j] if j < len(lines) else len(code)))
    elif lang == "go":
        for m in re.finditer(r"\bfunc\s*\(\s*(?:\w+\s+)?\*?\s*(\w+)(?:\[[^]]+\])?\s*\)\s*\w+\s*\(", code):
            op = code.find("{", m.end())
            if op >= 0:
                spans.append((m.group(1), m.start(), match_brace(code, op) + 1))
    else:
        for m in re.finditer(r"\b(?:class|interface|enum|struct|object|record)\s+(\w+)\b[^;{}]*\{", code):
            spans.append((m.group(1), m.start(), match_brace(code, m.end() - 1) + 1))

    # 外层先写、内层覆盖,故父类不能使用子类的建桶证据。
    owners = [0] * len(code)
    labels = ["<module>"]
    go_ids: Dict[str, int] = {}
    for name, a, b in sorted(spans, key=lambda item: (item[1], -item[2])):
        if lang == "go" and name in go_ids:
            owner = go_ids[name]
        else:
            labels.append(name)
            owner = len(labels) - 1
            go_ids[name] = owner
        owners[a:b] = [owner] * (b - a)
    return [(name,
             "".join(ch if owners[i] == owner or ch == "\n" else " " for i, ch in enumerate(nocomment)),
             "".join(ch if owners[i] == owner or ch == "\n" else " " for i, ch in enumerate(code)))
            for owner, name in enumerate(labels)]


def analyze_file(rel: str, text: str, lang: str, disabled: bool) -> Tuple[bool, List[Dict]]:
    nocomment, code = lex(text, lang)
    views = scope_views(nocomment, code, lang)
    module_eco = detect_ecosystems(views[0][1], views[0][2])
    findings: List[Dict] = []
    is_client = False
    for scope, nc, cd in views:
        eco = module_eco | detect_ecosystems(nc, cd)
        if not eco:
            continue
        is_client = True
        for finding in analyze_scope(rel, nc, cd, lang, disabled, eco):
            finding["scope"] = scope
            findings.append(finding)
    findings.sort(key=lambda f: (f["line"], f["rule"]))
    return is_client, findings


def analyze_scope(rel: str, nocomment: str, code: str, lang: str,
                  disabled: bool, eco: Set[str]) -> List[Dict]:
    findings: List[Dict] = []

    writes = list(WRITE_RE.finditer(code))
    if "alioss_js" in eco and lang == "js":
        writes += list(ALIOSS_PUT_RE.finditer(code))
        writes.sort(key=lambda m: m.start())
    creates = find_idents(CREATE_RE, code)
    checks = find_idents(CHECK_RE, code)
    has_ensure = bool(creates or checks)

    if writes and not has_ensure:
        w = writes[0]
        findings.append({
            "rule": "O1", "level": "INFO" if (disabled and DOWNGRADE_ON_CONFIG) else "WARN",
            "file": rel, "line": line_of(code, w.start()), "method": "",
            "message": "使用对象存储客户端写入对象(%s),但整个类里没有「桶是否存在 / 建桶」调用(bucketExists / "
                       "makeBucket / head_bucket / ensureBucket 等):存在首次写入失败风险,跨类封装需人工核%s"
                       % (w.group(0).strip(" .(:").strip() or "写入调用",
                          "(有效策略 auto_create_bucket=false,仅 O1 降为 INFO)" if disabled else ""),
            "hint": HINT,
        })

    if creates:
        pol = list(POLICY_RE.finditer(code)) + list(PUBLIC_ACL_STR_RE.finditer(nocomment))
        if pol:
            p = min(pol, key=lambda m: m.start())
            findings.append({
                "rule": "O2", "level": "WARN", "file": rel, "line": line_of(code, p.start()), "method": "",
                "message": "类里有建桶调用,同时修改桶策略 / ACL(%s):自动建桶只建桶,不改桶策略,默认私有"
                           % p.group(0), "hint": HINT,
            })

    if creates:
        for name, a, b in method_blocks(code, lang):
            body = code[a:b]
            cs = find_idents(CREATE_RE, body)
            if not cs or not READ_RE.search(body) or WRITE_RE.search(body):
                continue
            if "alioss_js" in eco and lang == "js" and ALIOSS_PUT_RE.search(body):
                continue
            findings.append({
                "rule": "O3", "level": "WARN", "file": rel, "line": line_of(code, a + cs[0].start()),
                "method": name,
                "message": "方法 %s 同时有读取与建桶且没有写入:读取路径不建桶(桶不存在时读取应如实失败 / 返回未找到)" % name,
                "hint": HINT,
            })

    seen_o4: Set[int] = set()
    for _ts, _te, ca, cb in catch_bodies(code, lang):
        scope_has_create = bool(find_idents(CREATE_RE, code[_ts:cb]))
        if not scope_has_create:
            continue
        body = code[ca:cb]
        for lm in LOG_RE.finditer(body):
            span = stmt_span(body, lm.start())
            sm = SENSITIVE_RE.search(span)
            if sm and (ca + lm.start()) not in seen_o4:
                seen_o4.add(ca + lm.start())
                findings.append({
                    "rule": "O4", "level": "WARN", "file": rel, "line": line_of(code, ca + lm.start()),
                    "method": "",
                    "message": "建桶失败的异常处理里把 %s 写进日志:日志不得输出密钥(secretKey / accessKey / password),"
                               "只提示「请检查账号是否有建桶权限」" % sm.group(0), "hint": HINT,
                })
    return findings


# ───────────────────────── 配置降级 ─────────────────────────

CONFIG_NAME_RE = re.compile(r"^(?:application[\w.-]*\.(?:ya?ml|properties)|bootstrap[\w.-]*\.(?:ya?ml|properties)|"
                            r"\.env(?:\..+)?|config[\w.-]*\.(?:json|ya?ml|toml|properties)|[\w.-]+\.toml)$")
FALSE_VALUES = {"false", "0", "no", "off"}


def _norm(s: str) -> str:
    return re.sub(r"[-_.\s]", "", s).lower()


def _is_target(path_keys: List[str]) -> bool:
    full = _norm("".join(path_keys))
    return "objectstorage" in full and full.endswith("autocreatebucket")


def _falsey(v) -> bool:
    return str(v).strip().strip("'\"").lower() in FALSE_VALUES


def config_disables(path: Path, text: str) -> bool:
    name = path.name
    if name.endswith(".json"):
        try:
            data = json.loads(text)
        except ValueError:
            return False

        def walk(node, keys):
            if isinstance(node, dict):
                for k, v in node.items():
                    if isinstance(v, (dict, list)):
                        if walk(v, keys + [str(k)]):
                            return True
                    elif _is_target(keys + [str(k)]) and _falsey(v):
                        return True
            elif isinstance(node, list):
                return any(walk(x, keys) for x in node)
            return False
        return walk(data, [])
    if name.endswith(".toml"):
        section: List[str] = []
        for ln in text.splitlines():
            s = ln.split("#", 1)[0].strip()
            m = re.match(r"^\[+\s*([^\]]+?)\s*\]+$", s)
            if m:
                section = [m.group(1)]
                continue
            m = re.match(r"^([\w.\-\"']+)\s*=\s*(.+)$", s)
            if m and _is_target(section + [m.group(1).strip("\"'")]) and _falsey(m.group(2)):
                return True
        return False
    if name.endswith((".yml", ".yaml")):
        stack: List[Tuple[int, str]] = []
        for ln in text.splitlines():
            if not ln.strip() or ln.lstrip().startswith("#"):
                continue
            m = re.match(r"^(\s*)([\w.\-]+)\s*:\s*(.*)$", ln.split(" #", 1)[0].rstrip())
            if not m:
                continue
            ind, key, val = len(m.group(1)), m.group(2), m.group(3).strip()
            while stack and stack[-1][0] >= ind:
                stack.pop()
            if val == "":
                stack.append((ind, key))
            elif _is_target([k for _i, k in stack] + [key]) and _falsey(val):
                return True
        return False
    for ln in text.splitlines():  # .properties / .env
        s = ln.strip()
        if not s or s.startswith("#"):
            continue
        s = re.sub(r"^export\s+", "", s)
        m = re.match(r"^([\w.\-]+)\s*[=:]\s*(.*)$", s)
        if m and _is_target([m.group(1)]) and _falsey(m.group(2).split(" #", 1)[0]):
            return True
    return False


# ───────────────────────── 遍历 / 主流程 ─────────────────────────

def is_test_path(rel_parts: Tuple[str, ...]) -> bool:
    if set(rel_parts[:-1]) & TEST_DIRS:
        return True
    return any(rx.match(rel_parts[-1]) for rx in TEST_FILE_RES)


def collect(root: Path, include_tests: bool):
    """返回 (源码文件, 配置文件, 遍历错误)。root 本身读不出来由调用方判 2。"""
    sources: List[Tuple[Path, str, str]] = []
    configs: List[Tuple[Path, str]] = []
    walk_errors: List[Dict] = []
    if root.is_file():
        lang = LANG_BY_SUFFIX.get(root.suffix)
        if lang:
            sources.append((root, root.name, lang))
        return sources, configs, walk_errors

    def onerror(e: OSError):
        walk_errors.append({"file": str(getattr(e, "filename", "") or ""), "error": str(e)})

    for dp, dns, fns in os.walk(root, onerror=onerror):
        dns[:] = sorted(d for d in dns if d not in EXCLUDED_DIRS)
        for fn in sorted(fns):
            p = Path(dp) / fn
            rel = p.relative_to(root).as_posix()
            parts = tuple(rel.split("/"))
            if CONFIG_NAME_RE.match(fn):
                configs.append((p, rel))
            lang = LANG_BY_SUFFIX.get(p.suffix)
            if not lang:
                continue
            if SKIP_TESTS_BY_DEFAULT and not include_tests and is_test_path(parts):
                continue
            sources.append((p, rel, lang))
    return sources, configs, walk_errors


def read_text(p: Path) -> str:
    with open(p, "rb") as fh:
        return fh.read().decode("utf-8", errors="replace")


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="对象存储自动建桶静态采集(维度 5 子检查)")
    ap.add_argument("path", type=Path, help="代码目录或单个源码文件")
    ap.add_argument("--json", action="store_true", help="JSON 输出")
    ap.add_argument("--strict", action="store_true", help="存在 WARN 时返回 1(INFO 不计)")
    ap.add_argument("--include-tests", action="store_true", help="同时扫描测试目录 / 测试文件")
    ap.add_argument("--auto-create-bucket", choices=("auto", "true", "false"), default="auto",
                    help="auto 自动发现配置(默认);true/false 显式策略优先,仅影响 O1 严重度")
    args = ap.parse_args(argv)

    root: Path = args.path
    if not root.exists():
        print("错误: 路径不存在: %s" % root, file=sys.stderr)
        return 2
    if root.is_dir() and not os.access(root, os.R_OK | os.X_OK):
        print("错误: 目录不可读: %s" % root, file=sys.stderr)
        return 2

    sources, configs, walk_errors = collect(root, args.include_tests)
    read_errors: List[Dict] = list(walk_errors)

    disabled = args.auto_create_bucket == "false"
    policy_source = "default" if args.auto_create_bucket == "auto" else "cli"
    config_files: List[str] = []
    if args.auto_create_bucket == "auto" and root.is_dir():
        for p, rel in configs:
            try:
                if config_disables(p, read_text(p)):
                    disabled = True
                    policy_source = "config"
                    config_files.append(rel)
            except OSError as e:
                read_errors.append({"file": rel, "error": str(e)})

    findings: List[Dict] = []
    client_files = 0
    ok_reads = 0
    for p, rel, lang in sources:
        try:
            text = read_text(p)
        except OSError as e:
            read_errors.append({"file": rel, "error": str(e)})
            continue
        ok_reads += 1
        is_client, fs = analyze_file(rel, text, lang, disabled)
        client_files += 1 if is_client else 0
        findings.extend(fs)

    if sources and ok_reads == 0:
        print("错误: 全部 %d 个候选源码文件都读不出来(例: %s)" % (len(sources), read_errors[0]["error"] if read_errors else "?"),
              file=sys.stderr)
        return 2
    if root.is_file() and not sources:
        print("错误: 不支持的文件类型: %s" % root, file=sys.stderr)
        return 2

    warn = sum(1 for f in findings if f["level"] == "WARN")
    info = sum(1 for f in findings if f["level"] == "INFO")
    result = {
        "scanned_files": ok_reads, "client_files": client_files, "findings": findings,
        "warn": warn, "info": info, "read_errors": read_errors,
        "skipped": client_files == 0 and not read_errors,
        "auto_create_bucket_disabled": disabled, "config_files": config_files,
        "auto_create_bucket_source": policy_source,
        "auto_create_bucket_mode": args.auto_create_bucket,
    }
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print("自动建桶策略: mode=%s, disabled=%s, source=%s" %
              (args.auto_create_bucket, str(disabled).lower(), policy_source))
        if result["skipped"]:
            print("未发现对象存储客户端使用,跳过(skipped,不等于通过)。")
        for f in findings:
            print("[%s] %s %s:%d %s" % (f["level"], f["rule"], f["file"], f["line"], f["message"]))
        if findings:
            print("修复提示: " + HINT)
        for e in read_errors:
            print("读取失败(结果为残缺样本): %s %s" % (e["file"], e["error"]), file=sys.stderr)
        print("共扫描 %d 个文件,对象存储使用文件 %d 个,WARN %d / INFO %d" % (ok_reads, client_files, warn, info))
    return 1 if (args.strict and warn) else 0


if __name__ == "__main__":
    sys.exit(main())
