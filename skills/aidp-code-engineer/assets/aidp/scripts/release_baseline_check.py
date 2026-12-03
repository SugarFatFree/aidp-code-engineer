#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""release_baseline_check.py — 约定 37「版本发布双轨部署基线」的确定性机器门。

## 为什么需要本脚本

约定 37 的判据链大多是"要记得做"的动作，而其中最伤人的几类错误恰恰是
**人眼逐行看必漏、脚本一秒抓到**的类型（下游两个项目的实跑回流）：

  · **占位符残留**（37.4-1）—— 全量配置是「拿到即可对照使用的示例配置」，
    `${XXX:__FILL_ME__}` / 无默认值的 `${ENV}` 满篇的配置拿到手没法用（下游实跑：
    一份全量配置 30 多处占位）。值要可见：写具体值，或 `${ENV:默认值}`。
  · **密码明文**（37.4-7）—— 只有密码类填虚构示例值，真实口令不进 git；
    IP / 账号 / 编码 / token 等按真实值填，不判凭据。
  · **环境绑定物残留**（37.3-4）—— schema 前缀 / TABLESPACE / STORAGE 没清干净，
    脚本被钉死在原环境，换环境执行必然失败。
  · **裸配置项**（37.4-9）—— 既无行内注释、上一行也非注释的配置行，部署方无从判断该不该改。
  · **失效相对链接** —— 目录调整后文档间引用断链，一次校验抓到 6 处。

「判据是确定性的，就不该靠自觉消费」——故把这些项固化成有退出码的硬门。

## 覆盖的 13 项校验

  1. 结构完整性        两轨对称落位（根下不得散落 .sql / 配置项清单）+ 全量轨目录 / README.md · 建表说明.md · 配置说明.md 就位
                      + 仓库里的 nginx / compose / k8s 运行时文件在 全量/ 有同名份（⛔ 不只收后端，37.4-2）
  2. YAML 语法         全量配置每个 .yml 逐文件解析 + .md 内 ```yaml 代码块逐块解析
  3. SQL 环境绑定物     schema 限定前缀 / TABLESPACE / STORAGE 命中数须为 0；建表幂等判据按 `project.sql_dialect`
                      可插拔（普通 SQL 的 `IF NOT EXISTS` 类，以方言能力表为准；⛔ 不再认「块内查 USER_TABLES +
                      EXECUTE IMMEDIATE」）
  4. 密码明文          密码类键（password / passwd / pwd / secret-key …）与 URL userinfo、
                      HTTP Basic 里的口令须为示例值（注释声明「示例值」或值含 Example）。
                      ★ 按 `project.visibility`：public / 未选择 = ERROR；internal（团队内闭源，凭据允许带入
                      提交）= 降为 INFO 并标注「项目性质=内部」，引导层副本口令也须与源码一致
  5. 占位符残留        `__FILL_ME__` / 无默认值的 `${ENV}` → ERROR；`${ENV:默认值}` 放行（37.4-1）
                      （补）部署 SQL（增量 + 全量）的 `__REPLACE…` / `REPLACE_WITH…` / `<…>` 尖括号占位与
                      「RAISE_APPLICATION_ERROR 拒绝占位值」→ ERROR（37.3-10）；部署说明 / 「测试环境与账号」里的
                      环境类尖括号占位（`<部署域名>` / `<BACKEND_URL>`）→ WARN；账号 / 令牌 / 租户 ID / 测试文件等
                      第三方来源占位白名单放行
  6. ${a.b} 引用可解析  被引用键须在合并后的配置集中存在或自带默认值（37.4-8）
  7. 注释完备性        「无行内注释且上一行非注释」的配置行数须为 0
  8. 生效形态唯一       多形态中间件配置同时只能有一组生效（其余整段注释）
  9. 相对链接有效性     .md 内相对链接目标存在
 10. 增量极简度        非清单的增量 .md 无 Markdown 表格、清单无 yaml 代码块、行内注释 ≤20 字符（约定 37.5-6）
 11. 全量核对可复核     `建表说明.md` / `配置说明.md` 须写明**剔除结论**与**导出源**（实例地址 + schema/库名）——
                      约定 37 全量基线的定义性判据「与真实环境交叉核对」，⛔ 二者均为 ERROR 级
 12. DDL 注释实查      本版有 `ADD COLUMN` 时，注释覆盖率须【实查库】并落既有 baseline 机器记录
                      （⛔ 校的是库里状态、不是脚本内容；委派 check_sql_ledger_comment.py）
 13. 引导层同形        `全量/` 根下的环境段副本（bootstrap-/application-{profile}.yml）与
                      `# 权威源码：` 声明的源码同形（环境变量名 / 写法 / 默认值），且跨 profile
                      不缺项（有意不配须 `# baseline-check: profile-skip <路径> <理由>`）（约定 37.4-2）

## 部署 SQL 只用普通 SQL（19–20，约定 37.3-11）与来源标记 / 外部资源 / 注释后果（21–23，B 类）

 19. 普通 SQL          不含 PL/SQL 匿名块（DECLARE / BEGIN）、不含独占一行的 `/` → ERROR（注释、字符串里的不算）；
                      块内做 DDL 幂等（EXECUTE IMMEDIATE / CREATE·ALTER·DROP）恒 ERROR、不可豁免；确需存储过程 / 触发器的脚本
                      用 `-- sql-plain-exempt: <理由>` 显式豁免（降 INFO 并在报告列出）。无法幂等的语句（DROP/ADD CONSTRAINT）
                      须在脚本末尾并注明「重复执行报不存在可忽略」、带 NOT EXISTS 保护的 UPDATE 须在脚本头写明「冲突时不会报错」
                      （均 WARN）；DM8 下游实测不可用的写法（`DROP CONSTRAINT IF EXISTS`）→ ERROR；脚本头
                      「其他环境须替换共 N 处」须与脚本按「替换项」统计的次数一致（不一致 ERROR，没列替换项 WARN）
 20. SQL 逐条验证      建表说明.md 须有「SQL 逐条验证」行：语句总数 / 成功 / 预期内报错（意外报错 > 0 → ERROR；总数与当前脚本
                      不一致 → WARN），或「未执行（部署前须验证）」（INFO）；验证本身只在用户授权的参照库由
                      `sql_verify.py run` 执行（约定 37「全程只读」的明确例外，缺省关闭，约定 37.3-13）
 21. 来源标记          架构约束 / ADR 里否定式约束句（禁止 / 不得 / 严禁…）无 `〔来源：…〕` 标记，或文档声称「应用会 / 不会自动做某事」
                      同行无 `〔来源：代码|测试 …〕` 依据 → WARN（逆向生成只写「现状」，B1 / B4；`check_constraint_provenance.py` 同一实现）
 22. 外部资源依赖      版本部署文档里「外部资源依赖表」的「由谁创建」为空 / 未知 / 不在枚举，或「部署前置」无用户确认来源 → WARN（B2）
 23. 配置注释后果      注释只写动作（必须先 / 提前）没写后果，或写了自动创建却没写所需权限与无权限表现 → WARN（B3）

## 配置增量专项（约定 37.2 / 37.5；强度读 `release.config_increment_gate`，缺省 WARN、显式 `error` 才 ERROR）

 14. 增量同名文件      全量轨相对上一版有差异的配置文件，`配置文件/增量/` 须有**同名**增量文件（清单不能代替）
 15. 增量键级一致      增量文件键集合 = 两版全量键级 diff 的「新增 + 取值变化」；清单「删除」表 = diff 删除集合，
                      清单其余表的每项都能在 diff 找到出处；指令型（nginx/compose/k8s）增量须标
                      「片段，禁止整文件覆盖现网」且不得等同全量整份
 首个版本无增量轨，两项都不检查（INFO）。diff / 增量文件 / 清单草稿由 `config_increment.py` 确定性生成。

## 注释与文档单信源（约定 37.4-12；恒 WARN，保守判据）

 18. 配置注释单信源    某键上方的多行注释（≥2 行、去标点空白后 ≥30 字）被整段复制进版本部署目录的某份 .md 且该 .md 提到此键
                      → WARN；单行 / 短注释、只引用键名、各写各的、全量与增量配置文件各带同一注释都不报（宁可漏报不要误报）

## 用法

    python3 AIDP_HOME/scripts/release_baseline_check.py --version V0.2.0
    python3 AIDP_HOME/scripts/release_baseline_check.py --version V0.2.0 --json
    python3 AIDP_HOME/scripts/release_baseline_check.py --version V0.2.0 --root /path/to/repo

退出码：0 = 无 ERROR（可能有 WARN/INFO）；1 = 有 ERROR；2 = 用法 / 路径错误。

★ 依赖：**标准库优先**。PyYAML 若可用则用于第 2 项严格语法校验，不可用时自动降级为
内置的轻量结构自检（Tab 缩进 / 缩进跳变 / 同层重复键）并给 INFO——**绝不因缺依赖而假通过**。
"""
import sys as _aidp_sys
from pathlib import Path as _AidpPath
_aidp_scripts = str(_AidpPath(__file__).resolve().parent)
if _aidp_scripts not in _aidp_sys.path:
    _aidp_sys.path.insert(0, _aidp_scripts)
from aidp_runtime import runtime_relpath, runtime_text
import aidp_config
import config_increment as ci
import sql_split
import sql_verify
import check_constraint_provenance
import check_object_storage
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

try:
    import yaml  # 可选：仅用于第 2 项严格语法校验
    _HAS_YAML = True
except Exception:                                   # pragma: no cover - 环境相关
    _HAS_YAML = False

# ── 判据常量（集中在此，便于下游按自身技术栈调整） ──────────────────────────────

# 3. SQL 环境绑定物：schema 限定前缀 "SCHEMA"."TABLE" / 表空间 / 存储子句
ENV_BOUND_SQL = (
    (re.compile(r'"[A-Za-z_][\w$]*"\s*\.\s*"[A-Za-z_][\w$]*"'), "schema 限定前缀（应为裸表名）"),
    (re.compile(r"\bTABLESPACE\b", re.I), "TABLESPACE 子句"),
    (re.compile(r"\bSTORAGE\s*\(", re.I), "STORAGE 存储子句"),
)

# COMMENT ON COLUMN "T"."C" IS '...' / COMMENT ON TABLE "T" IS '...'
# —— 列/表限定写法（带引号时的形态），非环境绑定物；匹配 schema 前缀前先整句摘除（见 check 3 注释）。
COMMENT_ON_RE = re.compile(
    r"COMMENT\s+ON\s+(?:COLUMN|TABLE)\b[^;]*;?", re.I | re.S)

# 3b. 全量轨迁移语句：全量是「从零建库」，出现 ALTER/迁移即说明增量轨内容混了进来。
#     约定 37 明写两轨绝不叠加执行——全量里带 ALTER，在一个空库上执行必然失败（改的表还不存在），
#     而在老库上执行又会二次改动。这是约定 37「两轨绝不叠加」最可机械判定的一面，
#     此前全文零判据：写进去也是「0 ERROR 🎉」放行。
MIGRATION_SQL = (
    (re.compile(r"\bALTER\s+TABLE\b", re.I), "ALTER TABLE（迁移语句）"),
    (re.compile(r"\bDROP\s+(?:COLUMN|CONSTRAINT|INDEX)\b", re.I), "DROP COLUMN/CONSTRAINT/INDEX"),
    (re.compile(r"\bRENAME\s+(?:TABLE|COLUMN|TO)\b", re.I), "RENAME（迁移语句）"),
    (re.compile(r"\bDROP\s+TABLE\b(?!\s+IF\s+NOT)", re.I), "DROP TABLE"),
)

# 4. 密码明文：敏感性只按「密码」划分（约定 37.4-7）。只有口令本身判 ERROR；
#    token / auth-code / api-key / access-key / 账号 / IP / 编码都按真实值填写，⛔ 不再判凭据——
#    此前把它们一并当凭据，下游按「示例值」口径填好的配置报了 14 条假 ERROR。
#    secret-key 收进来是因为它本质是口令（如 MinIO 的 secret-key 即 admin 账号口令）。
PASSWORD_KEY_RE = re.compile(r"(password|passwd|pwd|passphrase|secret[-_]?key)$", re.I)
# 非 YAML 文件（.properties / .env / nginx …）里的「密码键 = 值」
PASSWORD_KV_RE = re.compile(
    r"([\w.\-]*(?:password|passwd|pwd|passphrase|secret[-_]?key))[\"']?\s*[=:]\s*[\"']?([^\s\"';,]+)",
    re.I)
# 示例值识别：行内或上一行注释声明「示例值」，或值本身是固定示例形态（含 Example）
EXAMPLE_DECL = "示例值"
EXAMPLE_VALUE_RE = re.compile(r"example", re.I)

# 4（补）: 值里内嵌的口令——URL userinfo 的口令部分、HTTP Basic 解出的口令按密码判；
#          值里内嵌的 token 不判
URL_USERINFO_RE = re.compile(r"://([^/\s:@]+):([^/\s@]+)@")
BASIC_RE = re.compile(r"\bBasic\s+([A-Za-z0-9+/]{8,}={0,2})")

# 13. 引导层同形（约定 37.4-2）
PROFILE_FILE_RE = re.compile(r"^(bootstrap|application)-([\w.\-]+)\.ya?ml$", re.I)
SOURCE_DECL_RE = re.compile(r"权威源码\s*[:：]\s*`?([^\s`]+)`?")
PROFILE_SKIP_RE = re.compile(r"baseline-check:\s*profile-skip\s+([^\s#]+)\s+\S")
# 源码无默认值的 `${ENV}`：副本必须写明这句，第 5 项凭它放行无默认值写法
MUST_INJECT = "未注入即启动失败"
SOURCE_SKIP_DIRS = {".git", "node_modules", "target", "build", "dist", "docs", "memory", "out"}

# 5 / 6. 占位符残留与属性引用可解析（约定 37.4-1 / 37.4-8：值必须可见）
FILL_ME = "__FILL_ME__"
REF_RE = re.compile(r"\$\{([^}]*)\}")
# nginx 原生变量 `${host}`（全小写、无点）不是占位符
NGINX_VAR_RE = re.compile(r"^[a-z_][a-z0-9_]*$")

# 8. 多形态中间件：同一组内同时生效多于一个 → ERROR
# ★ 判据绑【解析出的全路径】，不绑原始行文本：YAML 是嵌套的，集群节点那行长这样
#   `    nodes: ...`（父级才是 `redis.cluster`），用行正则找 `redis.cluster` 永远匹配不到
#   —— 本项曾因此静默空跑，被自测的合成用例抓出来。
FORM_GROUPS = {
    "redis": (("单机", re.compile(r"(^|\.)redis\.host$", re.I)),
              ("集群", re.compile(r"(^|\.)redis\.cluster(\.|$)", re.I)),
              ("哨兵", re.compile(r"(^|\.)redis\.sentinel(\.|$)", re.I))),
}

MD_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)#][^)]*)\)")

# ★ 运行时部署配置文件（nginx / compose / k8s）——约定 37.2：完整文件属【全量轨】。
#   它们仍受【密码明文 / 占位残留 / 语法】校验，但**豁免 7 注释完备性**：
#   那一项是给"配置项清单式"配置用的（每项都要写业务含义与后果），
#   而 compose/k8s 大量是编排样板（image / ports / volumes），逐行要注释纯属噪音。
RUNTIME_DEPLOY_RE = ci.RUNTIME_DEPLOY_RE              # 与 config_increment.py 同一信源（增量生成 / B 类检查用同一口径）
# 仓库侧探测运行时部署文件用的收窄判据（任意 .conf 太宽：logback / supervisord 之类会被误收）
REPO_RUNTIME_RE = re.compile(r"^(nginx.*\.conf|docker-compose.*\.ya?ml|k8s-.*\.ya?ml)$", re.I)


class Report:
    """收集 ERROR / WARN / INFO 三级结论。ERROR 决定退出码。"""

    def __init__(self):
        self.errors, self.warns, self.notes = [], [], []
        # 项目性质（project.visibility 的 effective 值）：只影响凭据写法判据，由 run() 注入；缺省按最严的 public
        self.visibility = "public"

    def error(self, check, msg):
        self.errors.append({"check": check, "msg": msg})

    def warn(self, check, msg):
        self.warns.append({"check": check, "msg": msg})

    def note(self, check, msg):
        self.notes.append({"check": check, "msg": msg})


# ── 轻量 YAML 键抽取（不依赖 PyYAML；够用于配置文件这类扁平缩进结构） ──────────

def parse_config_lines(text):
    """把 YAML 文本解析成 [(行号, 全路径, 值原文, 是否注释行)]。

    只处理配置文件常见形态：`key:` / `key: value` / `- item` / `# 注释`。
    多行标量（`|` `>`）与流式集合不展开——它们不参与本脚本的键级判据，
    跳过比误判安全（宁可漏报也绝不错报，否则发布期天天被假红打断）。
    """
    out = []
    stack = []           # [(indent, key)]
    in_block_scalar_at = None    # 块标量的起始缩进，其下更深缩进行整体跳过
    for lineno, raw in enumerate(text.splitlines(), 1):
        if not raw.strip():
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        if in_block_scalar_at is not None:
            if indent > in_block_scalar_at:
                continue
            in_block_scalar_at = None
        stripped = raw.strip()
        if stripped.startswith("#"):
            out.append((lineno, None, None, True))
            continue
        if stripped.startswith("- "):
            continue                          # 列表项不产生键路径
        m = re.match(r"^([^:#\s][^:#]*?)\s*:(?:\s+(.*))?$", stripped)
        if not m:
            continue
        key = m.group(1).strip().strip('"\'')
        val = (m.group(2) or "").strip()
        while stack and stack[-1][0] >= indent:
            stack.pop()
        stack.append((indent, key))
        path = ".".join(k for _, k in stack)
        if val in ("|", ">", "|-", ">-", "|+", ">+"):
            in_block_scalar_at = indent
            val = ""
        out.append((lineno, path, val, False))
    return out


def yaml_sanity(text):
    """PyYAML 不可用时的降级结构自检：Tab 缩进 / 同层重复键。"""
    problems = []
    seen = {}
    for lineno, raw in enumerate(text.splitlines(), 1):
        if raw.startswith("\t") or re.match(r"^ *\t", raw):
            problems.append(f"第 {lineno} 行用 Tab 缩进（YAML 禁止 Tab）")
    for lineno, path, _val, is_comment in parse_config_lines(text):
        if is_comment or not path:
            continue
        if path in seen:
            problems.append(f"第 {lineno} 行键 `{path}` 与第 {seen[path]} 行重复")
        else:
            seen[path] = lineno
    return problems


def split_inline_comment(raw):
    """拆行内注释 → (代码部分, 注释文本或 None)。

    ⛔ 不能用 `raw.split("#")[0]`：口令里常含 `#`（`"#S3cret"`、`user:ab#cd@host`），一刀切会把值截短，
    后面的口令判据就看不到真实内容（漏检）。YAML / properties / nginx 的注释都要求 `#` 在行首或前面是空白，
    引号内的 `#` 也不算注释起点。
    """
    quote = None
    for i, ch in enumerate(raw):
        if quote:
            if ch == quote and raw[i - 1] != "\\":
                quote = None
        elif ch in "'\"" and (i == 0 or raw[i - 1].isspace() or raw[i - 1] in "=:[{,"):
            quote = ch
        elif ch == "#" and (i == 0 or raw[i - 1].isspace()):
            return raw[:i], raw[i + 1:]
    return raw, None


# ── 4 / 5 / 6 共用判据（YAML 键行、非 YAML 行、增量 yaml 代码块三处同口径） ──────────

PASSWORD_HINT = "密码类填虚构示例值，并在行内或上一行注释写明「示例值，非真实口令」"


def _declares_example(raw, prev):
    """行内注释或上一行注释声明了「示例值」。"""
    comment = split_inline_comment(raw)[1]
    if comment is not None and EXAMPLE_DECL in comment:
        return True
    p = (prev or "").strip()
    return p.startswith(("#", "//", ";")) and EXAMPLE_DECL in p


def _is_example(secret, raw, prev):
    return bool(EXAMPLE_VALUE_RE.search(secret)) or _declares_example(raw, prev)


def _embedded_passwords(value):
    """值里内嵌的口令：URL userinfo 的口令部分、HTTP Basic 解出的口令。"""
    import base64
    import binascii
    out = [("URL userinfo 内嵌口令", m.group(2)) for m in URL_USERINFO_RE.finditer(value)]
    for m in BASIC_RE.finditer(value):
        try:
            decoded = base64.b64decode(m.group(1), validate=True).decode("utf-8", "replace")
        except (binascii.Error, ValueError):
            continue
        if ":" in decoded:
            out.append(("HTTP Basic 内嵌口令", decoded.split(":", 1)[1]))
    return out


def _effective_values(value):
    """值的实际生效形态：`${NAME:默认值}` 取默认值（默认值就是示例值），其余取原值。"""
    defaults = [m.group(1).split(":", 1)[1] for m in REF_RE.finditer(value) if ":" in m.group(1)]
    return defaults if "${" in value else [value]


def _password_findings(key, value, raw, prev):
    """返回该行的密码明文命中标签列表；示例值 / 空值 / 无默认值的占位（另由 5 报）放行。"""
    hits = []
    value = value.strip().strip('"\'')
    for v in _effective_values(value):
        v = v.strip().strip('"\'')
        if key and PASSWORD_KEY_RE.search(key) and v and FILL_ME not in v \
                and not _is_example(v, raw, prev) and "密码类键" not in hits:
            hits.append("密码类键")
        for label, secret in _embedded_passwords(v):
            if secret and "${" not in secret and not _is_example(secret, raw, prev):
                hits.append(label)
    return hits


def _ref_findings(value, known_keys=None, nginx=False):
    """返回 [(检查项, 原文)]：占位符残留 / 引用不可解析。

    ✅ 放行：`${ENV:默认值}`（默认值即示例值，部署方一眼可见）、能解析的属性引用
       （被引用键在合并后的配置集中存在，或自带默认值）。
    ❌ 拦截：`__FILL_ME__`、无默认值的 `${ENV}`（值不可见）、解析不了的 `${a.b}`（启动失败）。
    known_keys=None 表示调用方拿不到完整配置集（如增量代码块），跳过可解析判定。
    """
    out = []
    if FILL_ME in value:
        out.append(("占位符残留", FILL_ME))
    for m in REF_RE.finditer(value):
        inner = m.group(1).strip()
        name, has_default = inner.split(":", 1)[0], ":" in inner
        if nginx and NGINX_VAR_RE.match(inner):
            continue
        if FILL_ME in inner or has_default:
            continue                          # __FILL_ME__ 已在上面报；带默认值放行
        if "." in name or name != name.upper():
            if known_keys is not None and name not in known_keys:
                out.append(("引用可解析", m.group(0)))
        else:
            out.append(("占位符残留", m.group(0)))
    return out


def _report_refs(rep, where, findings):
    for check, src in findings:
        if check == "占位符残留":
            hint = "" if getattr(rep, "visibility", "public") == "internal" else f"；{PASSWORD_HINT}"
            rep.error(check, f"{where} 残留占位 `{src}` —— 全量配置是「拿到即可对照使用的示例配置」，"
                             f"写具体值，或至少写成 `${{ENV:默认值}}` 让值可见（取基线环境实况值，"
                             f"不知道怎么填就用研发环境的值；约定 37.4-1）{hint}")
        else:
            rep.error(check, f"{where} 引用 `{src}`，但合并后的配置集中不存在该键（且无默认值）"
                             f"—— 启动期占位符解析会失败（约定 37.4-8）")


def _report_password(rep, where, why, detail=""):
    """密码明文命中：public / 未选择 = ERROR；internal = INFO（凭据允许带入提交，仍留痕不静默）。"""
    if getattr(rep, "visibility", "public") == "internal":
        rep.note("密码明文", f"{where} 含真实口令（{why}）{detail}—— 项目性质=内部（project.visibility=internal），"
                             f"凭据允许带入提交，仅提示；换成 public 项目前须改成 `${{ENV:示例值}}` 写法")
        return
    rep.error("密码明文", f"{where} 疑似真实口令（{why}）{detail}—— 真实口令不进 git（历史不可逆）；"
                          f"{PASSWORD_HINT}（如 `Nacos@Example2026`）")


def scan_entries(rep, label, text, known_keys=None, nginx=False):
    """对一段 YAML 文本的键行跑 4 / 5 / 6。返回 parse_config_lines 结果供调用方复用。"""
    entries = parse_config_lines(text)
    lines = text.splitlines()
    for lineno, path, val, is_comment in entries:
        if is_comment or path is None or not val:
            continue
        raw = lines[lineno - 1]
        prev = lines[lineno - 2] if lineno >= 2 else ""
        bare = split_inline_comment(val)[0].strip()
        where = f"{label}:{lineno} `{path}`"
        for why in _password_findings(path.split(".")[-1], bare, raw, prev):
            _report_password(rep, where, why)
        refs = _ref_findings(bare, known_keys, nginx)
        if MUST_INJECT in raw or MUST_INJECT in prev:
            # 源码故意无默认值、部署侧必须注入：与源码同形保留 `${ENV}` 是合规写法（约定 37.4-2）
            refs = [r for r in refs if not (r[0] == "占位符残留" and r[1] != FILL_ME)]
        _report_refs(rep, where, refs)
    return entries


# ── 各项校验 ──────────────────────────────────────────────────────────────────

def check_structure(ver_dir, rep):
    """1. 结构完整性：两轨对称落位 + 两轨是否都有交代（约定 37.2）。"""
    sql_full = ver_dir / "sql" / "全量"
    cfg_full = ver_dir / "配置文件" / "全量"
    # 三份说明文件的固定名（约定 37.2）：旧名 00_索引.md 已改名并精简
    for old, new in (("00_索引.md", "README.md"), ("sql/全量/00_索引.md", "sql/全量/建表说明.md"),
                     ("配置文件/全量/00_索引.md", "配置文件/全量/配置说明.md")):
        if (ver_dir / old).is_file() and not (ver_dir / new).is_file():
            rep.error("结构完整性", f"{ver_dir.name}/{old} 是旧名 —— 已改为 {new} 并精简内容"
                                  f"（约定 37.2）：`git mv` 后按新结构重写，越短越好")
    idx = ver_dir / "README.md"
    if not idx.is_file():
        # ★ ERROR 而非 WARN：它是约定 37「两套绝不叠加执行」的**唯一载体**。
        #   WARN 挡不住任何一步（本文件自陈），于是"双轨产出了、但没人说清哪套该用"可以一路发布出去。
        rep.error("结构完整性", f"缺 {ver_dir.name}/README.md —— 双轨场景导航（全新部署 / 升级 各拿哪些）没有落点")
    else:
        # 存在还不够：必须真写了两条互斥路径，否则等于一张空索引
        _t = idx.read_text(encoding="utf-8", errors="replace")
        _miss = [w for w in ("全新部署", "升级") if w not in _t]
        if _miss:
            rep.error("结构完整性",
                      f"{ver_dir.name}/README.md 未写明双轨场景导航（缺「{'」「'.join(_miss)}」路径）"
                      f" —— 约定 37 要求显式声明「全新部署走全量轨 / 升级走增量轨，两套绝不叠加执行」")

    # ★ 两轨落位：sql/ 与 配置文件/ 根下不得直放两轨产物（与 verify.py::check_deployment_two_track_layout
    #   同口径，但这里是**发布时刻**的门——旧结构会让新 glob 漏掉产物、运维照哪份跑说不清）
    stale = [f"sql/{f.name}" for f in sorted((ver_dir / "sql").glob("*.sql"))]
    stale += [f"配置文件/{f.name}" for f in sorted((ver_dir / "配置文件").glob("配置项清单*.md"))]
    for pat in ("*.conf", "docker-compose*.yml", "docker-compose*.yaml", "k8s-*.yaml", "k8s-*.yml"):
        stale += [f"配置文件/{f.name}" for f in sorted((ver_dir / "配置文件").glob(pat))]
    if stale:
        rep.error("结构完整性",
                  f"未按约定 37 两轨落位，以下产物仍散落在根：{', '.join(stale[:6])}"
                  + ("…" if len(stale) > 6 else "")
                  + " —— 增量轨应在 sql/增量/ 与 配置文件/增量/，nginx/compose/k8s 完整文件应在 "
                    "配置文件/全量/；按 `aidp-code-engineer` verify.py 给出的指引 `git mv` 搬迁并回写引用")
    for label, d, doc in (("SQL 全量轨", sql_full, "建表说明.md"), ("配置全量轨", cfg_full, "配置说明.md")):
        if not d.is_dir():
            rep.error("结构完整性",
                      f"{label}目录缺失：{d.relative_to(ver_dir.parent.parent)} —— "
                      f"约定 37「零变更的版本同样要产全量」，全量描述的是「当前代码要跑起来需要什么」")
            continue
        idx = d / doc
        if not idx.is_file():
            rep.error("结构完整性",
                      f"{label}缺 {doc} —— 在什么库执行什么 / 文件导到哪、来源与剔除结论没有落点，"
                      f"产物无法自证")
            continue
        # 新产物只含操作信息；来源与核对优先消费既有 baseline 的机器记录。
        # 保留历史文档只读兼容，不要求新说明复制剔除分析。
        state_path = ver_dir.parents[2] / "memory/.sprint-autopilot-baseline.json"
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
            evidence = state.get("deployment_baseline_checks", {}).get(ver_dir.name, {}).get(d.parent.name)
        except (OSError, ValueError):
            evidence = None
        if evidence is not None:
            actual = {p.relative_to(ver_dir).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                      for p in sorted(d.rglob("*")) if p.is_file() and p.suffix != ".md"}
            valid = (isinstance(evidence, dict) and evidence.get("source")
                     and evidence.get("read_method") and isinstance(evidence.get("excluded"), list)
                     and evidence.get("files") == actual)
            if not valid:
                rep.error("结构完整性", f"{label} 机器核对记录缺来源/只读方式/剔除结论或产物哈希已变化")
            continue
        # ★ 存在性 ≠ 自证。约定 37 全量轨的**核心判据**是「表清单以代码 ORM 声明为准，
        #   再与真实库交叉核对；**代码有而库查无 → 剔除并写明理由**」——而此前机器门只断言
        #   索引文件在，索引里到底有没有写这个结论一个字都不看。于是「凭空导出一份未经核对的表」
        #   跑一遍现有实现**不会触发任何检查**：门是绿的，最难的那一步没人验。
        #   ⛔ 只做**存在性**判定（有没有交代过），不判对错——对错要连真实库才知道，
        #   那是人的活；但"连交代都没有"是确定性可判的。
        try:
            _t = idx.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            _t = ""
        if "剔除" not in _t:
            # ⛔ ERROR 不是 WARN：门的放行判据是「有无 ERROR」，WARN 挡不住任何一步
            #   （同一脚本里「空 SQL 全量轨」已因同样理由从 WARN 提到 ERROR）。
            #   而「与真实环境交叉核对」正是约定 37 全量基线的**定义性判据**——只报 WARN 时，
            #   拿客户端默认连接直接导一份 DDL 当全量、索引里既无导出源也无剔除结论，
            #   脚本照样打「🎉 无 ERROR」exit 0，细则里两起真实回流一步都拦不住。
            #   兜底话术成本极低（"本版无剔除项（已交叉核对）"），不构成误伤。
            rep.error("结构完整性",
                      f"{label} {doc} 未见「剔除」相关结论 —— 约定 37 要求表清单以代码 ORM 声明为准"
                      f"再与真实库交叉核对，「代码有而库查无」的项须剔除并写明理由；"
                      f"新产物在 deployment_baseline_checks 记录 excluded 数组（无则 []），否则无从区分"
                      f"「核对过、没有要剔的」与「压根没核对」")
        # ★ 导出源断言：细则 37.3-2 反复强调「导出源必须是应用实际连接的那个库、
        #   写明实例地址 + schema 名」，而此前脚本里「导出源」三字只出现在一句错误提示文案中、
        #   **零断言**。两起真实回流（迁库后工具连旧库差 8 倍、同实例两 schema 表名重叠取错）
        #   在无此断言时跑一遍不会被拦住任何一步。
        if not any(k in _t for k in ("导出源", "实例", "schema", "Schema", "SCHEMA")):
            rep.error("结构完整性",
                      f"{label} {doc} 未写明**导出源**（应用实际连接的实例地址 + schema/库名）——"
                      f"约定 37：全量基线以「代码 × 真实环境」交叉核对为准，导出源不写清则无从复核"
                      f"这份基线到底来自哪个库；新产物把 source 留在 deployment_baseline_checks")
        # ★ 只读采集方式断言 —— 约定 37 的另一半（「产出过程全程只读」）的落点。
        #   ⚠️ 必须说清这条能做到什么、做不到什么：「采集时有没有执行过 DDL/DML」**无法从产物反推**
        #   （真写了库，仓库里也不会留下痕迹）。所以本项不假装能验证过程，它验的是
        #   **采集方式有没有被记下来、从而可被人复核**：37.6 要求 DDL 经元数据视图导出、
        #   配置经只读 API 拉取，那就把用的是哪个视图 / 哪个只读端点写进索引。
        #   「写了但撒谎」本项拦不住；「压根没交代过用什么方式采的」是确定性可判的 ——
        #   而后者正是此前的实际状态：全仓 grep「只读」在本脚本命中 0。
        if not any(k in _t for k in ("只读", "元数据视图", "information_schema",
                                     "INFORMATION_SCHEMA", "all_tab_", "ALL_TAB_")):
            rep.error("结构完整性",
                      f"{label} {doc} 未写明**只读采集方式**（DDL 走哪个元数据视图 / 配置走哪个只读 API）"
                      f" —— 约定 37.6 要求全程只读：不执行任何 DDL/DML、不改任何环境配置、不启动任何服务。"
                      f"新产物把 read_method 留在 deployment_baseline_checks，不复抄分析进操作说明")
    return sql_full, cfg_full


def _repo_runtime_files(root):
    """仓库里（docs/ 与 memory/ 之外）的运行时部署文件，以及是否存在前端子项目。"""
    files, has_frontend = [], False
    for cur, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SOURCE_SKIP_DIRS and not d.startswith(".")]
        rel = Path(cur).relative_to(root)
        if rel.parts[:2] == ("code", "frontend") and "package.json" in names:
            has_frontend = True
        if "test" in rel.parts or rel.parts[-2:] == ("src", "test"):
            continue                          # 测试夹具（testcontainers 的 compose 等）不是部署物
        for n in names:
            if REPO_RUNTIME_RE.match(n) or (n.lower().endswith(".conf")
                                            and Path(cur).name in ("nginx", "conf.d")):
                files.append(rel / n)
    return files, has_frontend


def check_runtime_files_presence(root, cfg_full, rep):
    """1（补）: 运行时部署文件不得漏收（约定 37.4-2 收录矩阵，⛔ 不只是后端）。

    真实回流：发布产出的 `配置文件/全量/` 只有后端配置，nginx 配置一份没有——收录矩阵此前只列
    引导层与配置中心两层，生成时 nginx / compose / k8s 与前端运行时配置整类被跳过、无任何提示。
    """
    if not cfg_full.is_dir():
        return
    idx = cfg_full / "配置说明.md"
    idx_text = idx.read_text(encoding="utf-8", errors="replace") if idx.is_file() else ""
    have = {p.name for p in cfg_full.rglob("*") if p.is_file()}
    repo_files, has_frontend = _repo_runtime_files(root)
    for rel in sorted(repo_files):
        if rel.name in have or rel.name in idx_text:
            continue
        rep.error("结构完整性",
                  f"仓库里有运行时部署文件 {rel.as_posix()}，配置文件/全量/ 却没有同名完整份 —— 全新部署照全量轨"
                  f"会漏掉它（约定 37.2 / 37.4-2）；收录完整份（口令换示例值），确不需要则在 配置说明.md 写明理由")
    repo_has_nginx = any(r.name.lower().startswith("nginx") or r.suffix == ".conf" for r in repo_files)
    if has_frontend and not repo_has_nginx and not any(n.lower().startswith("nginx") or n.lower().endswith(".conf") for n in have) \
            and "nginx" not in idx_text.lower():
        rep.warn("结构完整性",
                 "有前端子项目，但 配置文件/全量/ 无任何 nginx 配置、配置说明.md 也未提及 nginx —— 仓库里没有就从基线"
                 "环境只读取回现网那份；确无 nginx（如走其它网关 / 静态托管）就在 配置说明.md 写明（约定 37.4-2）")


# ── 建表幂等判据：按 project.sql_dialect 可插拔 ───────────────────────────────
# 判据 = 「普通 SQL 里重复执行是否无害」，不是某种写法：以方言能力表（reference/SQL方言能力表.md）为准，
# 达梦及能力表明确支持的方言认 `CREATE TABLE IF NOT EXISTS`（DM8 下游实测可用）。
# ⛔ 不再把「块内查 USER_TABLES + EXECUTE IMMEDIATE」当作合规幂等——PL/SQL 块与独占一行的 `/` 在逐条执行的
#    客户端里整体报错，本身就是缺陷（见 check_sql_plain）。无普通 SQL 幂等写法的方言，按约定 37.3-11 的
#    「无法幂等的语句放脚本末尾并注明重复执行报错可忽略」处理，不藏进块里。
# 方言 → 判据函数 (body, create_match) -> bool；新增方言用 `register_idempotency()`，未登记的方言回落通用判据。
_IF_NOT_EXISTS_RE = re.compile(r"CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\b", re.I)
_CREATE_TABLE_RE = re.compile(r"CREATE\s+TABLE\b", re.I)
IDEMPOTENT_RULE_DESC = {
    "default": "须写 CREATE TABLE IF NOT EXISTS",
    "dm": "普通 SQL 的 CREATE TABLE IF NOT EXISTS（DM8 下游实测）",
    "unsupported": "目标方言/版本未确认 IF NOT EXISTS 能力；不得用块伪造幂等，须说明重复执行边界",
}


def _idem_default(body, match):
    return bool(_IF_NOT_EXISTS_RE.match(body, match.start()))


_IDEMPOTENCY_RULES = {"default": _idem_default, "dm": _idem_default, "unsupported": lambda b, m: False}
_DIALECT_FAMILIES = [
    (re.compile(r"^(dm\d*|dameng.*|达梦.*)$", re.I), "dm"),
    (re.compile(r"^(oracle|oceanbase|sqlserver|mssql).*", re.I), "unsupported"),
]
# 方言能力表里「下游实测不可用」的写法（语法错误）：命中即 ERROR。只登记有下游实测证据的项。
_DM_RE = re.compile(r"^(dm\d*|dameng.*|达梦.*)$", re.I)


def register_idempotency(family, rule, patterns=()):
    """登记一种方言的建表幂等判据：rule(body, create_match)->bool；patterns 为 sql_dialect 的匹配正则。"""
    _IDEMPOTENCY_RULES[family] = rule
    for pattern in patterns:
        _DIALECT_FAMILIES.append((re.compile(pattern, re.I), family))


def _dialect_family(dialect):
    for pattern, family in _DIALECT_FAMILIES:
        if dialect and pattern.match(dialect.strip()):
            return family
    return "default"


def create_table_idempotency(body, dialect=None):
    """→ (CREATE TABLE 总数, 幂等数)；判据按方言族选取，未登记的方言回落通用 IF NOT EXISTS。"""
    rule = _IDEMPOTENCY_RULES.get(_dialect_family(dialect), _idem_default)
    matches = list(_CREATE_TABLE_RE.finditer(body))
    return len(matches), sum(1 for m in matches if rule(body, m))


def check_sql_env_bound(sql_full, rep, dialect=None):
    """3. SQL 环境绑定物残留（命中数须为 0）+ 建表幂等（判据按 sql_dialect）。"""
    if not sql_full.is_dir():
        return
    files = sorted(sql_full.glob("*.sql"))
    if not files:
        # ★ 与配置侧同级判 ERROR，不是 WARN：约定 37 明写「**零变更的版本同样要产全量**」，
        #   而全量轨回答的是"从零怎么搭"——目录里只有一份 `建表说明.md`、一个 `.sql` 都没有，
        #   等于这个版本没法从零部署。此前两轨力度不对称（配置侧空判 ERROR、SQL 侧空判 WARN），
        #   而门的放行判据是"有无 ERROR" → 空 SQL 全量轨可以 exit 0 直接放行。
        rep.error("SQL 环境绑定物",
                  f"{sql_full.name}/ 下无 .sql 文件 —— 全量轨回答「从零怎么搭」，"
                  f"空目录等于本版无法全新部署（约定 37：零变更的版本同样要产全量）")
        return
    for f in files:
        try:
            text = f.read_text(encoding="utf-8", errors="ignore")
        except Exception as e:
            rep.error("SQL 环境绑定物", f"{f.name} 读取失败：{e}")
            continue
        try:
            body = sql_split._scan(text, keep_identifiers=True)
        except ValueError as exc:
            rep.error("普通SQL", f"{f.name}: {exc}")
            continue
        # ★ 先摘掉 COMMENT ON COLUMN/TABLE 语句再匹配 schema 前缀：
        #   `"T_USER"."NAME"` 在 COMMENT ON COLUMN 里是**带引号时的列限定写法**（引号标识符的既有形态；不加引号的全大写写法同样可用，见 SKILL 核心原则 12，本门不据此判裸引号表名），
        #   与 `"SCHEMA"."TABLE"` 这种真·环境绑定物同形。不排除的话，一个正常建表脚本
        #   的每条列注释都算一次命中——下游实测 5 个脚本命中 163 次、**全部是列注释**。
        #   为迎合正则删列注释就是丢掉全部字段业务含义（违反约定 17），于是这条 ERROR
        #   **永远清不掉**：一个不可能变绿的硬门只会训练人忽略它，真出现残留时也没人看。
        scan_body = COMMENT_ON_RE.sub(" ", body)
        for pat, label in ENV_BOUND_SQL:
            hits = pat.findall(scan_body if label.startswith("schema") else body)
            if hits:
                rep.error("SQL 环境绑定物",
                          f"{f.name} 残留{label} × {len(hits)} —— 全量脚本必须可落到任意 schema / "
                          f"任意表空间，换环境执行会失败")
        # 3b 全量轨迁移语句（注释与字符串已剔除的 body 上匹配）
        for pat, label in MIGRATION_SQL:
            hits = pat.findall(body)
            if hits:
                rep.error("全量轨迁移语句",
                          f"{f.name} 含{label} × {len(hits)} —— 全量轨是「从零建库」，"
                          f"迁移语句属增量轨；混进来后在空库上必然执行失败（要改的表还不存在），"
                          f"在老库上又会造成二次改动。两轨绝不叠加执行（约定 37）")
        total, idem = create_table_idempotency(sql_split.strip_comments(text), dialect)
        if total and idem < total:
            rep.warn("SQL 环境绑定物",
                     f"{f.name} 有 {total} 处 CREATE TABLE、仅 {idem} 处带幂等判断（判据按 project.sql_dialect="
                     f"{dialect or '通用'}：{IDEMPOTENT_RULE_DESC.get(_dialect_family(dialect), IDEMPOTENT_RULE_DESC['default'])}）—— "
                     f"约定 37 要求建表一律幂等（共享表重复执行才无害）")


def _lines_between(lines, after_line, before_line):
    """原文第 after_line 行之后、第 before_line 行之前的行（1 起始、不含端点）。"""
    return lines[after_line:max(after_line, before_line - 1)]


def _plain_sql_files(ver_dir):
    for track in ("增量", "全量"):
        d = ver_dir / "sql" / track
        if d.is_dir():
            for f in sorted(d.glob("*.sql")):
                yield track, f


def check_sql_plain(ver_dir, rep, dialect=None):
    """19. 部署 SQL 只用普通 SQL（约定 37.3-11 / 37.3-12）：块 / `/` / 幂等末尾 / 保护式 UPDATE / 替换点计数。"""
    exempted = []
    for track, f in _plain_sql_files(ver_dir):
        try:
            text = f.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        rel = f"sql/{track}/{f.name}"
        lines = text.splitlines()
        try:
            blocks = sql_split.find_blocks(text)
        except ValueError as exc:
            rep.error("普通SQL", f"{rel}: {exc}")
            continue
        reason = sql_split.exemption_reason(text)
        how = ("改写为普通 SQL：幂等用方言自带语法（见 reference/SQL方言能力表.md），无法幂等的语句放脚本末尾并注明「重复执行"
               "报不存在可忽略」；需要中止 / 校验的逻辑用「应返回 0 行的核对查询 + 带 NOT EXISTS 保护的 UPDATE」代替 "
               "RAISE_APPLICATION_ERROR（冲突时不改任何行，脚本头写明「冲突时不会报错，必须先看核对结果」）")
        ddl_blocks = [b for b in blocks["anon"] if b["ddl"]]
        if ddl_blocks:
            rep.error("普通SQL", f"{rel} 第 {ddl_blocks[0]['line']} 行起有 PL/SQL 匿名块内做 DDL 幂等（EXECUTE IMMEDIATE / "
                                 f"CREATE·ALTER·DROP）× {len(ddl_blocks)} —— 块与独占一行的 `/` 在管理工具 / DBeaver / Navicat / "
                                 f"JDBC 逐条执行时整体报错，此用途不可豁免。{how}")
        other = [b for b in blocks["anon"] if not b["ddl"]] + blocks["objects"]
        if other:
            first = min(b["line"] for b in other)
            if reason and not blocks["anon"]:
                exempted.append((rel, len(other), reason))
            else:
                rep.error("普通SQL", f"{rel} 第 {first} 行起有 PL/SQL 块 / 存储对象（匿名块、TRIGGER / PROCEDURE / FUNCTION / "
                                     f"PACKAGE）× {len(other)}。{how}；确需存储过程 / 触发器：脚本内加注释 "
                                     f"`-- sql-plain-exempt: <理由>` 显式豁免（报告中列出）")
        if blocks["stray_slashes"]:
            rep.error("普通SQL", f"{rel} 第 {blocks['stray_slashes'][0]} 行有独占一行的 `/` × {len(blocks['stray_slashes'])} —— "
                                 f"这是客户端专用的块结束符，逐条执行的客户端会报语法错误，删掉；每条语句以分号结尾")
        if not (blocks["anon"] or blocks["objects"] or blocks["stray_slashes"]):
            stmts = sql_split.split_statements(text)
            if any(not st["terminated"] for st in stmts):
                rep.error("普通SQL", f"{rel} 末条语句未以分号结尾")
            if re.search(r"\bRAISE_APPLICATION_ERROR\b", sql_split.mask_sql(text), re.I):
                rep.error("普通SQL", f"{rel} 不得以 RAISE_APPLICATION_ERROR 中止，改用核对查询及保护式 UPDATE")
            kinds = [sql_split.statement_kind(sql_split.strip_comments(st["text"])) for st in stmts]
            if _DM_RE.match((dialect or "").strip()) and "drop_constraint_if_exists" in kinds:
                at = stmts[kinds.index("drop_constraint_if_exists")]
                rep.error("普通SQL", f"{rel} 第 {at['start_line']} 行 `DROP CONSTRAINT IF EXISTS` —— DM8 下游实测语法错误"
                                     f"（reference/SQL方言能力表.md）；改成不带 IF EXISTS 的 DROP CONSTRAINT，放脚本末尾并注明"
                                     f"「重复执行报不存在可忽略」")
            non_idem = [i for i, k in enumerate(kinds) if k in ("drop_constraint", "add_constraint")]
            if non_idem:
                first = non_idem[0]
                if any(k not in ("drop_constraint", "add_constraint") for k in kinds[first:]):
                    rep.warn("普通SQL", f"{rel} 第 {stmts[first]['start_line']} 行起的无法幂等语句（DROP / ADD CONSTRAINT）之后还有其它语句 —— "
                                        f"无法幂等的语句应集中放脚本末尾，否则重复执行时它的报错会遮住后面的语句（约定 37.3-11）")
                prev_end = stmts[first - 1]["end_line"] if first else 0
                gap = "\n".join(_lines_between(lines, prev_end, stmts[first]["start_line"]))
                if "可忽略" not in gap:
                    rep.warn("普通SQL", f"{rel} 第 {stmts[first]['start_line']} 行起的无法幂等语句前缺注释「重复执行报不存在可忽略」"
                                        f"—— 运维重复执行时无法区分可忽略报错与真故障（约定 37.3-11）")
            if "guarded_update" in kinds:
                first_stmt = stmts[0]["start_line"] if stmts else 1
                header = "\n".join(lines[:first_stmt - 1])
                if "冲突时不会报错" not in header:
                    rep.warn("普通SQL", f"{rel} 有带 NOT EXISTS 保护的 UPDATE，但脚本头未写明「冲突时不会报错，必须先看核对结果」"
                                        f"—— 保护式 UPDATE 在冲突时静默不改行，运维不看核对查询就会误以为已生效（约定 37.3-12）")
        count = sql_split.count_replacements(text)
        if count["declared"] is not None:
            if count["actual"] is None:
                rep.warn("普通SQL", f"{rel} 声明「其他环境须替换共 {count['declared']} 处」但没写「替换项：…」—— 手填次数易错"
                                    f"（下游事实：手填 7、实际 10），列出替换项字面量后由脚本统计（sql_verify.py count）")
            elif count["actual"] != count["declared"]:
                rep.error("普通SQL", f"{rel} 声明「其他环境须替换共 {count['declared']} 处」，脚本按替换项统计实际 {count['actual']} 处"
                                     f"（{'、'.join(f'{k}×{v}' for k, v in count['counts'].items())}）—— 次数由脚本统计、不得手填，"
                                     f"运维按错误数字替换必漏改（约定 37.3-12）")
    for rel, n, reason in exempted:
        rep.note("普通SQL", f"{rel} 含 {n} 个必须用块的存储对象 / 块，已按脚本内 `sql-plain-exempt` 显式豁免：{reason}")


def check_sql_verify_note(root, ver_dir, version, rep):
    """20. 建表说明里的「SQL 逐条验证」结果行（约定 37.3-13）：语句总数 / 成功 / 预期内报错，或「未执行（部署前须验证）」。

    验证本身只在用户授权的参照库上由 `sql_verify.py run` 执行（约定 37「全程只读」的明确例外，缺省关闭）；
    本项只核对结果有没有如实写进建表说明：缺行 WARN、未执行写法不全 WARN、有意外报错 ERROR、
    语句总数与脚本当前统计不一致（改脚本后没重验）WARN。
    """
    note = ver_dir / "sql" / "全量" / "建表说明.md"
    if not note.is_file():
        return
    try:
        text = note.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return
    state = aidp_config.sql_verify(str(root))
    m = sql_verify.NOTE_LINE_RE.search(text)
    if not m:
        rep.warn("SQL逐条验证", "建表说明.md 缺「SQL 逐条验证」结果行 —— 在用户授权的参照库上跑 `sql_verify.py run --version "
                                f"{version} --scope 全量 --execution-context <执行上下文> --write-note`（缺省关闭、须授权，约定 37.3-13）写入语句总数 / 成功 / 预期内报错；"
                                "没有可用库就写「SQL 逐条验证：未执行（部署前须验证）」")
        return
    line = m.group(0)
    if re.search(r"验证\s*[:：]\s*未执行", line):
        if "部署前须验证" not in line:
            rep.warn("SQL逐条验证", "「SQL 逐条验证」写了未执行，但没标「部署前须验证」—— 未验证的脚本必须提示运维部署前先验证（约定 37.3-13）")
        elif state["status"] == "ready":
            rep.warn("SQL逐条验证", "已开启 deployment.sql_verify 并有授权记录，建表说明却仍写「未执行」—— 跑 "
                                    f"`sql_verify.py run --version {version} --scope 全量 --execution-context <执行上下文> --write-note`")
        else:
            rep.note("SQL逐条验证", "部署 SQL 未在参照库逐条执行验证（deployment.sql_verify 缺省关闭 / 未授权 / 无可用库）—— 部署前须验证")
        return
    nums = sql_verify.NOTE_NUMS_RE.search(line)
    if not nums:
        rep.warn("SQL逐条验证", "「SQL 逐条验证」行格式不识别 —— 须写「语句总数 N，成功 S，预期内报错 E，意外报错 U」或「未执行（部署前须验证）」")
        return
    total, ok, expected = int(nums.group(1)), int(nums.group(2)), int(nums.group(3))
    unexpected = int(nums.group(4) or 0)
    if total != ok + expected + unexpected:
        rep.error("SQL逐条验证", f"「SQL 逐条验证」数字不自洽：总数 {total} ≠ 成功 {ok} + 预期内报错 {expected} + 意外报错 {unexpected}")
    if unexpected:
        rep.error("SQL逐条验证", f"参照库逐条验证有 {unexpected} 条意外报错 —— 脚本在参照库上重复执行不应报错（只有已标注的尾部 DROP CONSTRAINT "
                                 f"这类无法幂等的语句允许预期内报错），逐条修复后重验（约定 37.3-13）")
    scope_match = re.search(r"轨道\s+(增量|全量)", line)
    if not scope_match:
        rep.warn("SQL逐条验证", "验证记录缺显式单轨范围，无法判断验证的是哪套脚本；须分别验证，不能两轨叠加")
        return
    scope = scope_match.group(1)
    paths = sql_verify.version_scripts(root, version, scope)
    try:
        scripts = [sql_verify.split_file(f) for f in paths]
    except ValueError:
        rep.error("SQL逐条验证", "当前 SQL 无法安全拆分，既有执行记录失效")
        return
    actual = sum(x["total"] for x in scripts)
    if actual != total:
        rep.warn("SQL逐条验证", f"验证记录的语句总数 {total} 与当前单轨脚本统计 {actual} 不一致，须重新授权并验证")
    fingerprint = sql_verify.digest({str(f.relative_to(root)):hashlib.sha256(f.read_bytes()).hexdigest() for f in paths})
    if f"脚本指纹 {fingerprint}" not in line:
        rep.warn("SQL逐条验证", "验证记录的脚本指纹与当前内容不一致或缺失；即使语句数相同也须重验")
    pending = re.search(r"未执行\s+(\d+)", line)
    if pending and int(pending.group(1)):
        rep.error("SQL逐条验证", f"验证中止，仍有 {pending.group(1)} 条未执行，不能当作整轨通过")


def check_comment_consequence(ver_dir, rep):
    """23. 配置注释写后果、不只写动作（B3，约定 37.4-13）——恒为 WARN，保守判据。

    注释写了「必须先 / 提前 / 预先……」却没写不做会怎样（「所以必须先……，否则……」），或写了「自动创建」却没写
    所需账号权限与无权限时的表现 → WARN。只检「有没有写后果」，不检写得对不对。
    """
    labels = {"auto_create": "写了自动创建，但没写所需账号权限与无权限时的表现（如「不存在时首次使用自动创建，需账号有建桶权限；"
                             "无权限时存储不可用，日志提示检查权限」）",
              "action_only": "只写了动作（必须先 / 提前 / 预先……），没写不做会怎样（「所以必须先……，否则……」）"}
    for label, p, rel in _kv_config_files(ver_dir):
        try:
            text = p.read_text(encoding="utf-8")
        except Exception:
            continue
        for kind in ("auto_create", "action_only"):
            keys = [k for k, c in ci.consequence_findings(text, rel) if c == kind]
            if keys:
                rep.warn("配置注释后果", f"{label} 有 {len(keys)} 个配置项的注释{labels[kind]}：{_cap(keys)}")


EXT_CREATOR_ENUM = ("部署前置", "应用自动创建", "待确认")
_EXT_EMPTY_RE = re.compile(r"^[\s\-—–/、]*$|^(?:未知|不知道|不详|待定|tbd|todo|n/?a|无)$", re.I)
_EXT_USER_SOURCE_RE = re.compile(r"〔来源[:：]\s*用户确认\s*\d{4}-\d{2}-\d{2}[^〕]*〕")
_EXT_BUCKET_RE = re.compile(r"桶|bucket|\bOSS\b|minio|\bS3\b|对象存储", re.I)


def _table_cells(line):
    return [c.strip() for c in line.strip().strip("|").split("|")]


def external_resource_rows(text):
    """版本部署文档里的「外部资源依赖表」→ [(行号, 资源, 由谁创建, 整行文本)]；表头含「由谁创建」列才识别。"""
    rows, cols = [], None
    for no, line in enumerate(text.splitlines(), 1):
        if not line.strip().startswith("|"):
            cols = None
            continue
        cells = _table_cells(line)
        if cols is None:
            cols = cells.index("由谁创建") if "由谁创建" in cells else -1
            res = cells.index("资源") if "资源" in cells else 0
            head = (cols, res)
            continue
        if cols < 0 or re.fullmatch(r"[:\-\s|]+", line.strip()):
            continue
        cols_idx, res_idx = head
        if cols_idx < len(cells):
            rows.append((no, cells[res_idx] if res_idx < len(cells) else "", cells[cols_idx], line))
    return rows


def check_external_resources(ver_dir, rep, bucket_auto=True):
    """22. 外部资源依赖表（B2，约定 37 / reference/来源标记与外部资源依赖.md）——恒为 WARN。

    表里「由谁创建」为空 / 未知 / 不在枚举 → WARN；「部署前置」（资源必须预先存在、应用不会创建）是待确认风险项，
    没有 `〔来源：用户确认 日期〕` 一律 WARN，提示上浮给用户问「是否改成应用幂等自动创建」（默认倾向后者）。
    `object_storage.auto_create_bucket: false` 时，桶类资源的「部署前置」是用户已选的写法，缺来源只降为 INFO。
    没有这张表时不报（是否有外部资源依赖由代码决定，机器无从判断）。
    """
    for md in sorted(ver_dir.rglob("*.md")):
        try:
            text = md.read_text(encoding="utf-8")
        except Exception:
            continue
        rel = md.relative_to(ver_dir).as_posix()
        for no, res, creator, line in external_resource_rows(text):
            if _EXT_EMPTY_RE.match(creator):
                rep.warn("外部资源依赖", f"{rel}:{no} 资源「{res}」的「由谁创建」为空或未知 —— 逐项核对代码：只能填 部署前置 / 应用自动创建 / 待确认")
            elif not any(x in creator for x in EXT_CREATOR_ENUM):
                rep.warn("外部资源依赖", f"{rel}:{no} 资源「{res}」的「由谁创建」写成「{creator}」—— 只能填 部署前置 / 应用自动创建 / 待确认")
            elif "部署前置" in creator and not _EXT_USER_SOURCE_RE.search(line):
                msg = (f"{rel}:{no} 资源「{res}」标为「部署前置」（必须预先存在、应用不会创建）却没有用户确认来源 —— 这是待确认风险项，"
                       f"须上浮给用户问「是否改成应用幂等自动创建」（默认倾向后者：密钥各环境自配、资源名一般不变），"
                       f"确认保持前置的写 〔来源：用户确认 YYYY-MM-DD〕，⛔ 不得直接写成约束")
                if not bucket_auto and _EXT_BUCKET_RE.search(res):
                    rep.note("外部资源依赖", msg + "（object_storage.auto_create_bucket=false，桶类资源缺来源降为 INFO）")
                else:
                    rep.warn("外部资源依赖", msg)


def check_object_storage_policy(root, rep):
    """24. 对象存储默认自动建桶的静态线索；关闭时 O1/O2 降 INFO，读取失败显式报告覆盖缺口。"""
    result = check_object_storage.scan(root)
    if result["policy"]["status"] == "invalid":
        rep.warn("对象存储", result["policy"]["error"] + "，按缺省 true 检查")
    for finding in result["findings"]:
        emit = rep.note if finding["level"] == "INFO" else rep.warn
        emit("对象存储", f"{finding['file']}:{finding['line']} {finding['rule']} {finding['message']}")
    for error in result["read_errors"]:
        rep.warn("对象存储", f"{error['file']} 读取失败（{error['error']}），扫描不完整，不能当作通过")
    return result["policy"]["auto_create_bucket"]


def check_source_marks(root, rep):
    """21. 约束 / 自动行为声称的来源标记（B1 / B4，约定 7 / reference/来源标记与外部资源依赖.md）——恒为 WARN。"""
    for f in check_constraint_provenance.scan(root):
        why = ("否定式约束句无来源标记 —— 逆向生成只写「现状」，无来源降级为「当前未实现」，不得进入架构约束 / ADR"
               if f["kind"] == "constraint" else "声称「自动 / 不自动做某事」但同行没有 〔来源：代码|测试 …〕 依据")
        rep.warn("来源标记", f"{f['file']}:{f['line']} {f['text']} —— {why}")


def config_keys(cfg_full):
    """全量配置里全部 YAML 文件的键路径（属性引用可解析判定用）。"""
    keys = set()
    for f in cfg_full.rglob("*"):
        if f.is_file() and f.suffix.lower() in (".yml", ".yaml"):
            try:
                text = f.read_text(encoding="utf-8")
            except Exception:
                continue
            keys |= {p for _l, p, _v, c in parse_config_lines(text) if p and not c}
    return keys


def check_configs(cfg_full, rep):
    """2 / 4 / 5 / 6 / 7 / 8：配置侧全部逐文件判据。"""
    if not cfg_full.is_dir():
        return
    files = sorted(p for p in cfg_full.rglob("*")
                   if p.is_file() and p.suffix.lower() in (".yml", ".yaml"))
    if not files:
        rep.error("YAML 语法",
                  f"{cfg_full.name}/ 下无 .yml 配置产物 —— 配置中心层在仓库里没有第二信源，"
                  f"缺了它全新部署无从下手")
        return

    known_keys = config_keys(cfg_full)          # 6. 引用解析用：合并后的配置集
    for f in files:
        rel = f.relative_to(cfg_full)
        try:
            text = f.read_text(encoding="utf-8")
        except Exception as e:
            rep.error("YAML 语法", f"{rel} 读取失败：{e}")
            continue

        # 2. YAML 语法
        if _HAS_YAML:
            try:
                yaml.safe_load(text)
            except Exception as e:
                rep.error("YAML 语法", f"{rel} 解析失败：{str(e).splitlines()[0]}")
                continue
        else:
            for p in yaml_sanity(text):
                rep.error("YAML 语法", f"{rel} {p}")

        # 4 / 5 / 6. 密码明文 / 占位符残留 / 引用可解析
        entries = scan_entries(rep, str(rel), text, known_keys)
        lines = text.splitlines()
        is_runtime_deploy = bool(RUNTIME_DEPLOY_RE.match(f.name))
        live_paths = [p for _ln, p, _v, is_c in entries if p and not is_c]
        prev_was_comment = False
        for lineno, path, val, is_comment in entries:
            if is_comment:
                prev_was_comment = True
                continue
            if path is None:
                continue
            raw = lines[lineno - 1]

            # 7. 注释完备性：既无行内注释、上一行也非注释（运行时部署编排文件豁免，见 RUNTIME_DEPLOY_RE）
            has_inline = split_inline_comment(raw.split(":", 1)[-1])[1] is not None
            if val and not has_inline and not prev_was_comment and not is_runtime_deploy:
                rep.warn("注释完备性",
                         f"{rel}:{lineno} `{path}` 裸配置项（无行内注释、上一行也非注释）—— "
                         f"注释要写业务含义与后果（换环境是否必改 / 配错什么后果）")
            prev_was_comment = False

        # 8. 生效形态唯一
        for group, forms in FORM_GROUPS.items():
            active = [label for label, pat in forms
                      if any(pat.search(p) for p in live_paths)]
            if len(active) > 1:
                rep.error("生效形态唯一",
                          f"{rel} {group} 同时生效 {len(active)} 种形态（{' / '.join(active)}）—— "
                          f"框架只认其一、另一套静默失效；非当前形态须整段注释")


def check_nonyaml_runtime_files(cfg_full, rep):
    """4 / 5 / 6（补）: 键路径解析器管不到的行——非 YAML 运行时文件（典型 nginx.conf）逐行扫描。

    nginx.conf 走不进 YAML 解析器，但它照样会带口令（上游 basic auth、URL 内嵌口令）与
    占位写法。约定 37.2 把它归【全量轨】后，这份文件就在 `全量/` 里随 tag 冻结入 git，
    **真实口令一旦进去 git 历史不可逆**。
    """
    if not cfg_full.is_dir():
        return
    # ⛔ 此处原本是**白名单**（只认 nginx.conf / docker-compose* / k8s-*），于是
    #    `.properties` / `.env` / `.json` **一个都不扫**——实测合成基线里
    #    `spring.datasource.password=…` 全程 0 ERROR、exit 0 放行。
    #    `全量/` 下的一切都随 tag 冻结入 git，故改为**黑名单**：
    #    除 .md（说明文档）与 YAML（走上面的键路径解析）外，逐行扫。
    SKIP_SUFFIX = {".md", ".png", ".jpg", ".jpeg", ".gif", ".svg",
                   ".pdf", ".zip", ".gz", ".jar", ".woff", ".woff2", ".ttf", ".ico"}
    # ★ YAML 也要扫，但**只扫键路径解析器跳过的那些行**——它对 `- 列表项` 与块标量
    #   （`|` / `>` 之后的缩进块）整段 `continue`，于是 `- "Authorization: Basic …"`
    #   这类写法在两条路径上都无人过问。键行本身已由 scan_entries 覆盖，这里排除以免重复报。
    #   ⚠️ 键名判据必须**收紧到真正的 YAML 键**（无空格无引号）：写宽了会把
    #   `- "Authorization: Basic …"` 和块标量里的 `curl -H "Authorization: …"` 一并当成键行
    #   跳过——而这两种恰恰是本段唯一要抓的对象。
    _KEYLINE_RE = re.compile(r"^[A-Za-z_][\w.\-]*\s*:(\s|$)")
    known_keys = config_keys(cfg_full)
    for f in sorted(cfg_full.rglob("*")):
        if not f.is_file() or f.suffix.lower() in SKIP_SUFFIX:
            continue
        _yaml_only_unparsed = f.suffix.lower() in (".yml", ".yaml")
        nginx = f.suffix.lower() == ".conf"
        rel = f.relative_to(cfg_full)
        try:
            lines = f.read_text(encoding="utf-8", errors="ignore").splitlines()
        except Exception:
            continue
        for i, raw in enumerate(lines, 1):
            ln = split_inline_comment(raw)[0].strip()
            if not ln:
                continue
            if _yaml_only_unparsed and _KEYLINE_RE.match(ln):
                continue                        # 键行归 YAML 路径，避免重复报
            prev = lines[i - 2] if i >= 2 else ""
            where = f"{rel}:{i}"
            whys = []
            for m in PASSWORD_KV_RE.finditer(ln):
                whys += _password_findings(m.group(1), m.group(2), raw, prev)
            whys += [w for w in _password_findings("", ln, raw, prev) if w not in whys]
            if whys:
                _report_password(rep, where, " / ".join(whys), f"：{ln[:70]} ")
            _report_refs(rep, where, _ref_findings(ln, known_keys, nginx))


def _leaf_map(text):
    """YAML 文本 → {完整配置路径: (去注释的值, 行号)}，只收有值的叶子键。"""
    out = {}
    for lineno, path, val, is_comment in parse_config_lines(text):
        if is_comment or not path or not val:
            continue
        out[path] = (split_inline_comment(val)[0].strip().strip('"\''), lineno)
    return out


def _env_form(value):
    """`${VAR:默认}` → (VAR, 默认 或 None)；非整值环境变量写法 → None。"""
    m = re.fullmatch(r"\$\{([A-Za-z_][\w.\-]*)(?::(.*))?\}", value)
    return (m.group(1), m.group(2)) if m else None


def _find_sources(root, name):
    hits = []
    for cur, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SOURCE_SKIP_DIRS and not d.startswith(".")]
        if name in files:
            hits.append(Path(cur) / name)
    return hits


def check_profile_snapshots(root, cfg_full, rep):
    """13. 引导层环境段副本与源码同形 + 跨 profile 补齐（约定 37.4-2）。

    副本自己声明「权威是源码、改副本不生效」——那它就必须与源码同形：下游实跑里源码 prod 的
    配置中心地址 / 账号 / 口令故意不给默认值（没注入即启动失败），副本却写死了值或 `__FILL_ME__`；
    且副本只照抄目标 profile 一份源文件，dev 有、prod 没有的 `log-impl` 整个漏掉、无任何提示。
    """
    if not cfg_full.is_dir():
        return
    for f in sorted(p for p in cfg_full.iterdir() if p.is_file() and PROFILE_FILE_RE.match(p.name)):
        rel = f.relative_to(cfg_full)
        try:
            text = f.read_text(encoding="utf-8")
        except Exception:
            continue
        declared = SOURCE_DECL_RE.findall(text)
        sources = [root / s for s in declared]
        missing_decl = [s for s, p in zip(declared, sources) if not p.is_file()]
        if missing_decl:
            rep.error("引导层同形", f"{rel} 声明的权威源码不存在：{', '.join(missing_decl)} —— 路径写错或源码已改名，副本无从核对")
            continue
        if not sources:
            found = _find_sources(root, f.name)
            if len(found) != 1:
                rep.warn("引导层同形",
                         f"{rel} 未在文件头写 `# 权威源码：<源码路径>`，且仓库内同名源码 {len(found)} 份、无法唯一定位"
                         f" —— 同形与跨 profile 补齐无法核对（约定 37.4-2）")
                continue
            sources = found
        copy = _leaf_map(text)
        lines = text.splitlines()
        skipped = set(PROFILE_SKIP_RE.findall(text))
        kind, profile = PROFILE_FILE_RE.match(f.name).groups()
        for src in sources:
            srel = src.relative_to(root).as_posix()
            source = _leaf_map(src.read_text(encoding="utf-8", errors="replace"))
            # ① 源码有 → 副本必须同形
            for path, (sval, _ln) in source.items():
                if path not in copy:
                    if path not in skipped:
                        rep.error("引导层同形", f"{rel} 漏项 `{path}`（源码 {srel} 有）—— 副本须与源码同形")
                    continue
                cval, cln = copy[path]
                where = f"{rel}:{cln} `{path}`"
                # internal：口令也照写源码真实值（凭据允许带入提交）；public：口令可换示例值
                pw = bool(PASSWORD_KEY_RE.search(path.split(".")[-1])) and rep.visibility != "internal"
                sform, cform = _env_form(sval), _env_form(cval)
                if sform:
                    if not cform or cform[0] != sform[0]:
                        rep.error("引导层同形", f"{where} 源码是 `{sval}`，副本须保留同一环境变量 `${{{sform[0]}:…}}` 写法，现为 `{cval}`")
                    elif sform[1] is None:
                        ctx = lines[cln - 1] + (lines[cln - 2] if cln >= 2 else "")
                        if MUST_INJECT not in ctx:
                            rep.error("引导层同形", f"{where} 源码无默认值（未注入即启动失败），副本须在该行或上一行注释写明"
                                                   f"「源码没有默认值，{MUST_INJECT}，部署侧必须注入」")
                    elif cform[1] != sform[1] and not pw:
                        rep.error("引导层同形", f"{where} 默认值须照抄源码 `{sform[1]}`，现为 `{cform[1]}`（只有口令换示例值）")
                elif cform:
                    rep.error("引导层同形", f"{where} 源码是写死值，副本 ⛔ 不得自行改成环境变量写法 `{cval}`")
                elif cval != sval and not pw:
                    rep.error("引导层同形", f"{where} 须照写源码的写死值 `{sval}`，现为 `{cval}`（只有口令换示例值）")
            # ② 副本有、源码无 → 不生效
            for path, (_v, cln) in copy.items():
                if path not in source:
                    rep.error("引导层同形", f"{rel}:{cln} `{path}` 源码 {srel} 里没有 —— 副本里的项不会生效，"
                                           f"须同步补进源码（⛔ 不能只改副本）")
            # ③ 跨 profile 缺项
            union = {}
            for sib in sorted(src.parent.glob(f"{kind}-*.y*ml")):
                m = PROFILE_FILE_RE.match(sib.name)
                if not m or sib == src:
                    continue
                for path in _leaf_map(sib.read_text(encoding="utf-8", errors="replace")):
                    union.setdefault(path, sib.name)
            for path, sib in sorted(union.items()):
                if path in source or path in copy or path in skipped:
                    continue
                rep.error("引导层同形",
                          f"{rel} 缺 `{path}`（{sib} 有、{profile} 没有）—— 同一服务各 profile 应是同一组配置项；"
                          f"补成 `${{环境变量:默认值}}`（默认值按目标环境语义取，⛔ 不照抄 dev）并同步补进源码，"
                          f"有意不配则写 `# baseline-check: profile-skip {path} <理由>`")


def check_increment_values(ver_dir, rep):
    """4 / 5 / 6（增量轨）: `配置文件/增量/*.md` 的 yaml 代码块同口径——发布期配置两轨都不留占位、不放真实口令。"""
    inc = ver_dir / "配置文件" / "增量"
    if not inc.is_dir():
        return
    for md in sorted(inc.glob("*.md")):
        rel = md.relative_to(ver_dir)
        try:
            text = md.read_text(encoding="utf-8")
        except Exception:
            continue
        for i, block in enumerate(re.findall(r"```ya?ml\n(.*?)```", text, re.S), 1):
            scan_entries(rep, f"{rel} 第 {i} 个 yaml 代码块", block)   # 无完整配置集，不判可解析
    # 同名增量配置文件（A1）与全量同为真实配置：占位 / 口令 / 语法判据同口径（片段无完整配置集，不判引用可解析）
    for f in sorted(p for p in inc.rglob("*") if p.is_file() and p.suffix.lower() in (".yml", ".yaml")):
        rel = f.relative_to(ver_dir)
        if RUNTIME_DEPLOY_RE.match(f.name):
            continue
        try:
            text = f.read_text(encoding="utf-8")
        except Exception:
            continue
        if _HAS_YAML:
            try:
                yaml.safe_load(text)
            except Exception as e:
                rep.error("YAML 语法", f"{rel} 解析失败：{str(e).splitlines()[0]}")
        else:
            for p in yaml_sanity(text):
                rep.error("YAML 语法", f"{rel} {p}")
        scan_entries(rep, str(rel), text)


# 零变更声明的识别词：约定 37.5-7 要求「在版本根 README.md 写清『为什么是零』+ 判据」。
# ⛔ 只认**显式**声明，不做语义猜测——猜错的方向是"把没写当成写了"，正是本检查要堵的。
_ZERO_DECL_RE = re.compile(
    r"(无增量|零增量|本版无[^\n]{0,8}(变更|改动|脚本)|增量[^\n]{0,6}(为空|无内容|无脚本|无变更)"
    r"|无需(执行|升级)[^\n]{0,8}(增量|脚本)?)")


def is_first_version(ver_dir):
    """`docs/deployment` 下没有更早的版本目录即首版（`归档` / `tools` 与非版本目录不计；版本号按数字段比较）。

    首版没有「已有环境」，增量轨回答的「怎么升级」无从谈起——不建增量目录、检查器跳过（INFO）。
    判据与配置增量生成共用 `config_increment.previous_version_dir`（上一版也由它给出）。
    """
    if ci.version_key(ver_dir.name) is None:
        return False
    return ci.previous_version_dir(ver_dir) is None


def check_increment_presence(ver_dir, rep):
    """9bis. 增量轨存在性（约定 37.2 两轨对称 + 37.5-7 零变更显式成文）。

    ⛔ 本项补的是一处**只断言了一半**的不对称：全量轨缺失判 ERROR（`check_configs` /
    `check_sql_env_bound` 都有"空即 ERROR"），而增量轨这一侧连"存不存在"都没人问 ——
    `check_increment_terseness` 首行就是 `if not inc.is_dir(): return`。
    于是**从未产出过增量轨的版本，12 项门照样打「🎉 无 ERROR」放行发布**。

    判据按约定 37.5-7 定，⛔ 不是"空即报错"：**零变更是合法结论**（增量轨回答的是
    "已有环境怎么升级"，本版真没改就真的无需升级动作）。不合法的是**空得没有交代** ——
    原文：「在版本根 `README.md` 写清『为什么是零』+ 判据……**不产出空文件，也不省略说明**」。
    ⇒ 三态：有内容 → 过；空但索引里有显式零变更声明 → INFO 过；空且无声明 → ERROR。

    这样「本版确实无变更」与「压根没产增量轨」才第一次在机器上可分辨 ——
    此前两者产物完全同形（都是一个不存在的目录）。
    """
    idx = ver_dir / "README.md"
    idx_text = ""
    if idx.is_file():
        idx_text = idx.read_text(encoding="utf-8", errors="replace")
    declared = bool(_ZERO_DECL_RE.search(idx_text))
    first = is_first_version(ver_dir)

    for sub, pat, cn in (("sql", "*.sql", "SQL"), ("配置文件", "**/*", "配置")):
        inc = ver_dir / sub / "增量"
        # 配置增量既可以只有清单 .md，也可以是同名增量配置文件（yml / properties / conf …）：任一真实文件即算有产出
        has = inc.is_dir() and any(p.is_file() and not p.name.startswith(".") for p in inc.glob(pat))
        if has:
            rep.note("增量轨存在性", f"{sub}/增量/ 有产出（{cn} 升级路径已交代）")
        elif first:
            rep.note("增量轨存在性",
                     f"{ver_dir.name} 是首个版本（docs/deployment 下无更早版本）：没有「已有环境」可升级，"
                     f"{sub}/增量/ 不建、本项跳过；零变更声明只用于非首版（约定 37.5-7）")
        elif declared:
            rep.note("增量轨存在性",
                     f"{sub}/增量/ 为空，但版本 README.md 已显式声明本版零变更 —— 合法（约定 37.5-7）")
        else:
            rep.error("增量轨存在性",
                      f"{sub}/增量/ 缺失或为空，且版本 README.md 未显式声明本版零变更 —— "
                      f"「本版真没改」与「压根没产增量轨」产物完全同形，运维无从判断升级要不要做。"
                      f"按约定 37.5-7：确为零变更就在版本根 README.md 写清「为什么是零」+ 判据"
                      f"（SQL 另附只读核验脚本让结论可自证），⛔ 不产出空文件、也不省略说明")


def check_increment_terseness(ver_dir, rep):
    """10. 增量极简度（约定 37.5-6）：增量侧的 Markdown 只讲「改了什么」，不做第二份论述。

    下游实测：判定方法、执行建议、风险评估、各环境对照表全塞进增量文档 → **真正要看的被淹没**
    （6 份文档 414 行 → 精简后 168 行，-59%，信息零丢失）。判据是确定性的，就不该靠自觉：

      · **行内注释 > 20 字符**（代码块内）→ 注释该写"是什么 / 必配可选"，写不下就说明在写论证；
      · **Markdown 表格**：`配置项清单.md` 现在就是「索引 + 变更摘要」，表格是它的正文形态（约定 37.5-6 / A1），
        不再报；其它增量 `.md` 仍不应有表格（那是「代码块 + 下方表格」两处对照，或各环境对照 / 判定依据表）；
      · **清单里的 yaml 代码块** → 清单不再重复粘贴配置内容：新增 / 变化的内容在同名增量文件里，清单只指向它。

    都是 WARN 不是 ERROR：篇幅是可读性问题，硬拦发布不成比例；但必须**被看见**。
    """
    inc = ver_dir / "配置文件" / "增量"
    if not inc.is_dir():
        return
    for md in sorted(inc.glob("*.md")):
        rel = md.relative_to(ver_dir)
        try:
            lines = md.read_text(encoding="utf-8").splitlines()
        except Exception:
            continue
        in_code, tables, long_cmts, yaml_blocks = False, 0, [], 0
        is_manifest = md.name.startswith("配置项清单")
        for i, raw in enumerate(lines, 1):
            s = raw.strip()
            if s.startswith("```"):
                if not in_code and re.match(r"```\s*ya?ml\b", s, re.I):
                    yaml_blocks += 1
                in_code = not in_code
                continue
            if in_code:
                # 代码块内：取 # 之后的行内注释（整行注释也算，它同样承载"改了什么"）
                cmt = split_inline_comment(raw)[1]
                if cmt is not None:
                    cmt = cmt.strip()
                    if len(cmt) > 20:
                        long_cmts.append((i, cmt))
            else:
                # 表格判定：`| a | b |` 形态的分隔行或数据行
                if s.startswith("|") and s.count("|") >= 3:
                    tables += 1
        if is_manifest and yaml_blocks:
            rep.warn("增量极简度",
                     f"{rel} 含 {yaml_blocks} 个 yaml 代码块 —— 清单只做索引与变更摘要，新增 / 取值变化的内容"
                     f"在 配置文件/增量/ 的同名增量文件里，不在清单重复粘贴（约定 37.5-6）")
        if tables and not is_manifest:
            rep.warn("增量极简度",
                     f"{rel} 含 {tables} 行 Markdown 表格 —— 增量只用代码块；"
                     f"「代码块 + 下方表格」两处对照必然漂移，各环境差异归 全量/配置说明.md")
        for i, cmt in long_cmts[:5]:
            rep.warn("增量极简度",
                     f"{rel}:{i} 行内注释 {len(cmt)} 字符 > 20 —— 「{cmt[:24]}…」"
                     f"；注释只写\"是什么 / 必配可选\"，论证归 git 提交记录")
        if len(long_cmts) > 5:
            rep.warn("增量极简度", f"{rel} 另有 {len(long_cmts) - 5} 处超长行内注释（已省略）")


def _gate_report(rep, gate):
    """A1 / A2 的强度：`release.config_increment_gate`，缺省 warn，显式 error 才判 ERROR（A 类检查专用，B / C 恒 WARN）。"""
    return rep.error if gate == "error" else rep.warn


def _cap(items, n=8):
    shown = "、".join(items[:n])
    return shown + (f" 等共 {len(items)} 项" if len(items) > n else "")


def check_config_increment(ver_dir, rep, gate="warn"):
    """14 / 15. 配置增量：同名增量文件（A1）+ 键级一致（A2）。强度由 `release.config_increment_gate` 控制（缺省 WARN）。

    全量轨每个与上一版全量有差异的配置文件，`配置文件/增量/` 必须有**同名**文件，只含本版新增或取值变化的节点
    （指令型 nginx / compose / k8s 只含改动块，且标注「片段，禁止整文件覆盖现网」）；清单 `配置项清单.md` 只做索引。
    增量内容必须与「上一版全量 vs 本版全量」的键级 diff 一致（`config_increment.py` 生成）：
      · 增量文件的键集合 = diff 的「新增 + 取值变化」；
      · 清单的「删除」表 = diff 的「删除」集合，清单的「新增 / 取值变化」表每项都能在 diff 找到出处。
    首个版本无增量轨，不检查；上一版没有 `配置文件/全量/` 时无法对照，INFO 跳过。
    """
    emit = _gate_report(rep, gate)
    prev = ci.previous_version_dir(ver_dir)
    if prev is None:
        rep.note("增量同名文件", f"{ver_dir.name} 是首个版本：没有增量轨，配置增量（同名文件 / 键级一致）不检查")
        return
    if not (prev / "配置文件" / "全量").is_dir():
        rep.note("增量同名文件", f"上一版 {prev.name} 没有 配置文件/全量/，无法做键级对照，本项跳过")
        return
    items = ci.plan(prev, ver_dir)
    inc_dir = ver_dir / "配置文件" / "增量"
    inc_files = {p.relative_to(inc_dir).as_posix(): p for p in sorted(inc_dir.rglob("*"))
                 if p.is_file() and p.suffix.lower() != ".md" and not p.name.startswith(".")} if inc_dir.is_dir() else {}
    by_file = {i["file"]: i for i in items}
    gen_cmd = runtime_text("python3 __AIDP_HOME__/scripts/config_increment.py generate --version {v} --write",
                           __file__).replace("{v}", ver_dir.name)
    hint = (f"（{prev.name} → {ver_dir.name} 全量键级 diff；键值型用 `{gen_cmd}` 生成，指令型由人写改动块）")

    # A1：有差异的全量配置文件必须有同名增量文件
    missing = [i["file"] for i in items if ci.needs_increment_file(i) and i["file"] not in inc_files]
    if missing:
        emit("增量同名文件",
             f"全量轨相对上一版 {prev.name} 有差异的配置文件，配置文件/增量/ 下缺同名增量文件：{_cap(missing)}。"
             f"清单 配置项清单.md 只做索引，不能代替增量文件——运维拿不到可直接合并进现网的内容 {hint}")
    else:
        rep.note("增量同名文件", "有差异的全量配置文件在增量轨均有同名增量文件（或本版配置无差异）")

    # 无差异 / 无对应全量却有增量文件
    stray = [rel for rel in inc_files if rel not in by_file or not ci.needs_increment_file(by_file[rel])]
    if stray:
        emit("增量键级一致",
             f"增量文件在全量轨没有对应的有差异文件（文件没变化不生成；名字须与全量同名同相对路径）：{_cap(stray)}")

    # A2：键集合与 diff 一致 + 指令型标注
    for rel, f in sorted(inc_files.items()):
        item = by_file.get(rel)
        if item is None or not ci.needs_increment_file(item):
            continue
        text = f.read_text(encoding="utf-8", errors="replace")
        if item["kind"] == "kv":
            want = set(item["added"]) | set(item["changed"])
            have = ci.increment_keys(text, rel)
            lack, extra = sorted(want - have), sorted(have - want)
            if lack or extra:
                parts = []
                if lack:
                    parts.append(f"diff 有而增量文件缺：{_cap(lack)}")
                if extra:
                    parts.append(f"增量文件有而 diff 没有（未变化的键不该进增量）：{_cap(extra)}")
                emit("增量键级一致", f"增量文件 {rel} 的键集合与 {prev.name} → {ver_dir.name} 键级 diff 的「新增 + 取值变化」不一致 —— "
                                    + "；".join(parts) + " " + hint)
        else:
            full = (ver_dir / "配置文件" / "全量" / rel)
            if full.is_file() and ci._norm_text(text) == ci._norm_text(full.read_text(encoding="utf-8", errors="replace")):
                emit("增量键级一致",
                     f"增量文件 {rel} 与全量同名文件内容相同 —— 指令型增量只写改动的块（location / server / service），"
                     f"整份文件会让部署方覆盖现网的证书路径、限流、白名单")
            elif ci.FRAGMENT_MARK not in re.sub(r"\s+", "", text):
                emit("增量键级一致",
                     f"指令型增量文件 {rel} 未标注「片段，{ci.FRAGMENT_MARK}」—— 文件头与每块注释还要写明插入位置与生效动作（如 nginx -s reload）")

    # 清单 vs diff
    manifest = inc_dir / "配置项清单.md"
    kv_items = [i for i in items if i["kind"] == "kv" and i["status"] in ("added", "changed", "removed")]
    rows = ci.parse_manifest(manifest.read_text(encoding="utf-8", errors="replace")) if manifest.is_file() else \
        {"added": set(), "changed": set(), "removed": set()}
    d_add = {(i["file"], k) for i in kv_items for k in i["added"]}
    d_chg = {(i["file"], k) for i in kv_items for k in i["changed"]}
    d_del = {(i["file"], k) for i in kv_items for k in i["removed"]}
    fmt = lambda s: [f"{f}:{k}" for f, k in sorted(s)]
    if d_del != rows["removed"]:
        lack, extra = d_del - rows["removed"], rows["removed"] - d_del
        parts = []
        if lack:
            parts.append(f"diff 的删除项清单里没列：{_cap(fmt(lack))}")
        if extra:
            parts.append(f"清单列了但 diff 没有这些删除：{_cap(fmt(extra))}")
        emit("增量键级一致", "配置项清单.md 的「删除」表与键级 diff 的删除集合不一致 —— " + "；".join(parts)
             + ("（清单不存在）" if not manifest.is_file() else ""))
    ghosts = (rows["added"] - d_add) | (rows["changed"] - d_chg)
    if ghosts:
        emit("增量键级一致", f"配置项清单.md 的「新增 / 取值变化」表里有 diff 找不到出处的项：{_cap(fmt(ghosts))}")


def _kv_config_files(ver_dir):
    """本版全量 + 增量下的键值型配置文件（yml / yaml / properties，且不是 nginx / compose / k8s）→ [(显示名, Path, 相对名)]。"""
    out = []
    for track in ("全量", "增量"):
        base = ver_dir / "配置文件" / track
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*")):
            if not p.is_file() or p.name.startswith("."):
                continue
            rel = p.relative_to(base).as_posix()
            if ci.file_kind(rel) == "kv":
                out.append((f"配置文件/{track}/{rel}", p, rel))
    return out


def check_address_annotations(ver_dir, rep):
    """16 / 17. 地址类配置项的内外网标注（B1）与文件头说明（B2）——恒为 WARN。

    凡 URL / 地址 / 端点类配置项，注释须写明「内网地址」或「外网地址」及使用方：后端调用的写内网，浏览器使用 / 跳转的写外网；
    既被后端调用又下发给浏览器的，注明两者分别用哪个键、不能混用。含地址类配置的文件头统一写一行
    「研发、测试可同值，生产内外网独立、互不可达，必须分别填写」。

    ⛔ 本检查**只能检「是否标注」，不能检「标得对不对」**：内外网取决于代码里该值的实际使用点（后端调用还是浏览器使用），
    不是键名也不是值形态能推出来的——标对没有，仍由人按使用点核对。
    nginx 的 proxy_pass / root 等指令不在此列（nginx 注释只写「换环境必改」和该写什么），故只扫键值型应用配置，
    `nginx*.conf` / `*.conf` / docker-compose / k8s 一律不扫、不误报（B3）。
    """
    for label, p, rel in _kv_config_files(ver_dir):
        try:
            text = p.read_text(encoding="utf-8")
        except Exception:
            continue
        total, missing = ci.address_findings(text, rel)
        if missing:
            rep.warn("地址内外网标注",
                     f"{label} 有 {len(missing)} 个地址类配置项的注释未标明内网 / 外网：{_cap(missing)} —— "
                     f"注释写「内网地址」或「外网地址」及使用方（后端调用写内网；浏览器使用或跳转写外网，须用户浏览器可达；"
                     f"既被后端调用又下发给浏览器的，注明两者分别用哪个键、不能混用）。判定依据是代码里的实际使用点，不凭键名猜")
        if total and ci.HEADER_KEY not in ci.header_comment(text):
            rep.warn("内外网文件头说明",
                     f"{label} 含地址类配置，但文件头缺统一说明 —— 文件头写一行「{ci.HEADER_SENTENCE}」")


def check_comment_single_source(ver_dir, rep):
    """18. 注释与文档只留一份信源（C1）——恒为 WARN，保守判据。

    键的含义 / 取值 / 换环境是否必改只写在配置文件注释里；文档只写配置文件里没有的内容（文件去向、生效步骤、公共配置依赖、
    导出源与剔除结论），引用某个键时指向文件、不复制值与解释。
    判据（宁可漏报不要误报）：某键上方的**多行**注释（≥2 行、去标点空白后 ≥30 字）被整段搬进了版本部署目录里的某份 `.md`，
    且该 `.md` 提到这个键。单行 / 短注释、只引用键名、各写各的解释都不报；
    全量与增量两份配置文件各带同一注释是设计（增量沿用原注释），不算重复。
    """
    mds = {}
    for md in sorted(ver_dir.rglob("*.md")):
        try:
            mds[md.relative_to(ver_dir).as_posix()] = md.read_text(encoding="utf-8")
        except Exception:
            continue
    if not mds:
        return
    seen = set()
    for label, p, rel in _kv_config_files(ver_dir):
        try:
            text = p.read_text(encoding="utf-8")
        except Exception:
            continue
        for key, md_name in ci.duplicate_explanations(text, rel, mds):
            if (key, md_name) in seen:
                continue
            seen.add((key, md_name))
            rep.warn("配置注释单信源",
                     f"配置键 `{key}`（{label}）上方的多行解释被整段复制进了 {md_name} —— 键的含义 / 取值 / 换环境是否必改"
                     f"只留在配置文件注释，文档改为指向该文件（只写文件去向、生效步骤、公共配置依赖、导出源与剔除结论）")


def check_yaml_blocks_and_links(ver_dir, rep):
    """2（.md 内 yaml 代码块）+ 9（相对链接有效性）。"""
    for md in sorted(ver_dir.rglob("*.md")):
        rel = md.relative_to(ver_dir)
        try:
            text = md.read_text(encoding="utf-8")
        except Exception:
            continue
        for i, block in enumerate(re.findall(r"```ya?ml\n(.*?)```", text, re.S), 1):
            if _HAS_YAML:
                try:
                    yaml.safe_load(block)
                except Exception as e:
                    rep.error("YAML 语法",
                              f"{rel} 第 {i} 个 yaml 代码块解析失败：{str(e).splitlines()[0]}")
            else:
                for p in yaml_sanity(block):
                    rep.error("YAML 语法", f"{rel} 第 {i} 个 yaml 代码块 {p}")
        for target in MD_LINK_RE.findall(text):
            t = target.split("#")[0].strip()
            if not t or re.match(r"^[a-z][a-z0-9+.\-]*://", t) or t.startswith("mailto:"):
                continue
            if not (md.parent / t).exists():
                rep.error("相对链接", f"{rel} 链接目标不存在：{target}")


def check_ddl_comment_verified(root, ver_dir, version, rep):
    """12. 正式发布本版新增列的实查机器证据，委派 check_sql_ledger_comment.py。"""
    script = root / runtime_relpath("", __file__) / "scripts" / "check_sql_ledger_comment.py"
    if not script.is_file():
        rep.note("DDL 注释实查", "check_sql_ledger_comment.py 不存在，本项跳过")
        return
    try:
        cp = subprocess.run([sys.executable, str(script), "--root", str(root),
                             "--version", version, "--json"],
                            capture_output=True, text=True, timeout=120)
        res = json.loads(cp.stdout or "{}")
    except Exception as exc:                                     # noqa: BLE001
        rep.note("DDL 注释实查", f"判定不可用（{exc}），本项跳过")
        return
    st = res.get("status")
    if st == "no-add-column":
        return                       # 本版不涉及改表结构，静默
    if st == "baseline-missing":
        # 依赖的 baseline 状态文件根本不存在（非 autopilot 项目 / 尚未建立）：无从核验实查记录，如实跳过，
        # 不把原始异常（`[Errno 2] …`）当 ERROR；有该文件但缺实查记录才是 ERROR（见下）。
        rep.note("DDL 注释实查", f"{res.get('detail')} —— 本项跳过：本版增量含 ADD COLUMN，请由基线采集器报告或人工"
                                f"对 ALL_COL_COMMENTS / information_schema.COLUMNS 实查注释覆盖，并在 baseline 建立后补记录")
        return
    if res.get("passed"):
        rep.note("DDL 注释实查", res.get("detail") or "已实查并落台账")
        return
    rep.error("DDL 注释实查",
              (res.get("detail") or "本版新增列的注释覆盖率未实查")
              + "（约定 37.5bis ②：查 ALL_COL_COMMENTS / information_schema.COLUMNS 的"
                "**实际状态**，把结果留在 baseline 的 deployment_sql_checks；脚本里写了 COMMENT 不算）")


# ── 5（补）占位残留（SQL + 部署 / 自测文档，约定 37.3-10 / 37.4-7 / 38）──────────────────
# 自有系统的值（园区 ID、地址、端口、桶名…）写基线环境真实值；部署 SQL 不得要求部署前手改。
# SQL：`__REPLACE_…__` / `REPLACE_WITH_…` / `<…>` 尖括号占位 / 「RAISE_APPLICATION_ERROR 拒绝占位值」→ ERROR。
# 文档（部署说明、「测试环境与账号」）：环境类尖括号占位（`<部署域名>` / `<BACKEND_URL>`）→ WARN；
# 第三方 / 个人来源的占位（账号、令牌、租户 ID、测试文件、获取方式）是合规写法，白名单放行。
SQL_PLACEHOLDER_RES = (
    (re.compile(r"__[A-Za-z0-9_]*REPLACE[A-Za-z0-9_]*__?", re.I), "`__REPLACE…` 占位"),
    (re.compile(r"\bREPLACE[_-]WITH[_-]\w*|\b(?:REPLACE|CHANGE)_ME\b", re.I), "`REPLACE_WITH…` 占位"),
    (re.compile(r"(?<![\w)\]])<(?![=>\s])[^<>\n=()']{1,40}(?<!\s)>"), "`<…>` 尖括号占位"),
)
SQL_RAISE_RE = re.compile(r"\bRAISE_APPLICATION_ERROR\b|\bRAISE\s+EXCEPTION\b|\bSIGNAL\s+SQLSTATE\b", re.I)
SQL_RAISE_NEAR_RE = re.compile(r"__\w*REPLACE\w*__?|REPLACE[_-]WITH|占位|请替换|未替换|未填写|<[^<>\n]{1,40}>", re.I)
SQL_MANUAL_HINT_RE = re.compile(r"部署前[^\n]{0,6}(人工|手工|须|需|请)[^\n]{0,6}(填写|替换|修改|确认)|"
                                r"(人工|手工)(填写|替换|修改)")
DOC_ANGLE_RE = re.compile(r"(?<![\w)\]])<(?![=>\s!/])([^<>\n`|]{1,40}?)>")
DOC_ENV_NAME_RE = re.compile(r"(域名|地址|URL|HOST|\bIP\b|端口|PORT|ENDPOINT|桶|BUCKET|入口|前端|后端|库名|数据库|"
                             r"SCHEMA|NACOS|MINIO|REDIS|环境|CONTEXT|BASE)", re.I)
THIRD_PARTY_NAME_RE = re.compile(r"(账号|用户名|口令|密码|令牌|token|租户|tenant|测试文件|文件|获取方式|account|"
                                 r"user|passw|secret|api[-_]?key)", re.I)


def _sql_code_lines(text):
    """去掉 `--` 行注释与 `/* */` 块注释，保留行号。"""
    text = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), text, flags=re.S)
    return [(i, ln) for i, ln in enumerate((re.sub(r"--[^\n]*", "", ln) for ln in text.splitlines()), 1)]


def check_placeholder_residue(root, ver_dir, version, rep):
    """5（补）占位残留：部署 SQL（增量 + 全量）与部署说明 / 测试环境文档。"""
    for track in ("增量", "全量"):
        d = ver_dir / "sql" / track
        if not d.is_dir():
            continue
        for f in sorted(d.glob("*.sql")):
            try:
                text = f.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            rel = f"sql/{track}/{f.name}"
            code = _sql_code_lines(text)
            for pat, label in SQL_PLACEHOLDER_RES:
                hits = [(i, m.group(0)) for i, ln in code for m in pat.finditer(ln)
                        if not (label.startswith("`<") and THIRD_PARTY_NAME_RE.search(m.group(0)))]
                if hits:
                    rep.error("占位残留",
                              f"{rel} 含 {label} × {len(hits)}（如第 {hits[0][0]} 行 `{hits[0][1]}`）—— 部署 SQL 不得要求部署前手改"
                              f"（约定 37.3-10）：写基线环境真实值，或从配置表 / 配置中心读取，或由执行工具绑定变量")
            lines = [ln for _i, ln in code]
            for i, ln in code:
                if SQL_RAISE_RE.search(ln):
                    window = "\n".join(lines[max(0, i - 5):i + 4])
                    if SQL_RAISE_NEAR_RE.search(window):
                        rep.error("占位残留",
                                  f"{rel}:{i} 疑似「占位值拒绝执行」校验（RAISE 邻近出现占位 / 请替换）—— 脚本与真实环境脱节，"
                                  f"运维一跑就失败；改写成基线环境真实值或绑定变量（约定 37.3-10）")
                        break
            if SQL_MANUAL_HINT_RE.search("\n".join(ln for ln in text.splitlines() if ln.lstrip().startswith(("--", "/*", "*")))):
                rep.warn("占位残留", f"{rel} 的注释写了「部署前人工填写 / 替换」—— 部署 SQL 不应要求手改，"
                                    f"改为真实值 / 读配置 / 绑定变量（约定 37.3-10）")
    docs = [ver_dir / "README.md"]
    docs += sorted((ver_dir / "部署流程").rglob("*.md")) if (ver_dir / "部署流程").is_dir() else []
    docs.append(root / "docs" / "testing" / version / "研发自测" / "01_测试环境与账号.md")
    for doc in docs:
        if not doc.is_file():
            continue
        try:
            text = doc.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        found = []
        for i, ln in enumerate(text.splitlines(), 1):
            for m in DOC_ANGLE_RE.finditer(ln):
                name = m.group(1)
                if "://" in name or "@" in name or "=" in name or THIRD_PARTY_NAME_RE.search(name):
                    continue
                if DOC_ENV_NAME_RE.search(name):
                    found.append((i, m.group(0)))
        if found:
            rel = doc.relative_to(root).as_posix()
            rep.warn("占位残留",
                     f"{rel} 含环境类尖括号占位 × {len(found)}（如第 {found[0][0]} 行 `{found[0][1]}`）—— 自有系统的入口 / 地址 / "
                     f"端口等环境信息从部署基线配置读取并写真实值，推导值标注「推导值，未核实」（约定 37.4-7 / 38）；"
                     f"账号、令牌、租户 ID、测试文件这类第三方来源占位可保留")


def run(root, version):
    rep = Report()
    ver_dir = root / "docs" / "deployment" / version
    if not ver_dir.is_dir():
        return rep, None, f"部署目录不存在：docs/deployment/{version}"
    state = aidp_config.project_visibility(str(root))
    rep.visibility = state["effective"]
    rep.visibility_state = state
    if state["status"] == "needs-choice":
        rep.note("项目性质", runtime_text(
            "project.visibility 尚未选择，按 public 处理（凭据一律写 `${ENV:示例值}`，真实口令判 ERROR）；"
            "请用户选择一次：`python3 __AIDP_HOME__/scripts/aidp_config.py set project.visibility internal|public`"
            "（internal = 团队内闭源，凭据允许带入提交）", __file__))
    elif state["status"] == "invalid":
        rep.warn("项目性质", f"project.visibility 非法（{state.get('error')}），已按 public 处理；"
                             f"改为 internal / public 或 null")
    sql_full, cfg_full = check_structure(ver_dir, rep)
    check_runtime_files_presence(root, cfg_full, rep)
    check_sql_env_bound(sql_full, rep, aidp_config.sql_dialect(str(root)))
    check_sql_plain(ver_dir, rep, aidp_config.sql_dialect(str(root)))
    check_sql_verify_note(root, ver_dir, version, rep)
    check_configs(cfg_full, rep)
    check_nonyaml_runtime_files(cfg_full, rep)
    check_increment_values(ver_dir, rep)
    check_profile_snapshots(root, cfg_full, rep)
    check_increment_presence(ver_dir, rep)
    check_increment_terseness(ver_dir, rep)
    gate = aidp_config.config_increment_gate(str(root))
    if gate["status"] == "invalid":
        rep.warn("配置增量强度", f"release.config_increment_gate 非法（{gate.get('error')}），已按缺省 warn 处理；"
                                 f"改为 warn / error 或 null")
    check_config_increment(ver_dir, rep, gate["effective"])
    check_address_annotations(ver_dir, rep)
    check_comment_single_source(ver_dir, rep)
    check_comment_consequence(ver_dir, rep)
    bucket_auto = check_object_storage_policy(root, rep)
    check_external_resources(ver_dir, rep, bucket_auto=bucket_auto)
    check_source_marks(root, rep)
    check_yaml_blocks_and_links(ver_dir, rep)
    check_ddl_comment_verified(root, ver_dir, version, rep)
    check_placeholder_residue(root, ver_dir, version, rep)
    if not _HAS_YAML:
        rep.note("YAML 语法", "PyYAML 不可用，已降级为内置结构自检（Tab 缩进 / 同层重复键）——"
                              "严格语法校验建议在有 PyYAML 的环境补跑一次")
    return rep, ver_dir, None


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="约定 37 版本发布双轨部署基线 —— 13 项确定性校验")
    ap.add_argument("--version", required=True, help="版本号，如 V0.2.0（对应 docs/deployment/<version>/）")
    ap.add_argument("--root", default=".", help="仓库根目录，默认当前目录")
    ap.add_argument("--only", choices=["links"], default=None,
                    help="只跑某一类检查：links = 相对链接有效性。"

                         "供 Step 3.3.7 B 写完部署流程/清单/checklist 后【提前】单跑——"

                         "新建双轨文档时相对深度极易差一层（下游实测写成 ../../../ 实际需 ../../../../），"

                         "等到 3.3.7.9 才发现要回头改一圈")

    ap.add_argument("--json", action="store_true", help="机读 JSON 输出")
    args = ap.parse_args(argv)

    root = Path(args.root).resolve()
    if args.only == "links":
        # 只跑相对链接有效性：供 3.3.7 B 写完部署文档后提前自查，不必等到 3.3.7.9 全量门
        ver_dir = root / "docs" / "deployment" / args.version
        if not ver_dir.is_dir():
            msg = f"版本目录不存在：{ver_dir.relative_to(root)}"
            print(json.dumps({"ok": False, "fatal": msg}, ensure_ascii=False)
                  if args.json else f"❌ {msg}", file=None if args.json else sys.stderr)
            return 2
        rep = Report()
        check_yaml_blocks_and_links(ver_dir, rep)
        links = [e for e in rep.errors if e["check"] == "相对链接"]
        if args.json:
            print(json.dumps({"ok": not links, "only": "links", "errors": links,
                              "count": len(links)}, ensure_ascii=False, indent=2))
        elif links:
            print(f"❌ 相对链接失效 {len(links)} 处（docs/deployment/{args.version}/）：", file=sys.stderr)
            for e in links:
                print(f"   · {e['msg']}", file=sys.stderr)
            print("   → 新建双轨文档时目录深度差一层极常见，逐条核对 ../ 层数", file=sys.stderr)
        else:
            print(f"[OK] 相对链接全部有效（docs/deployment/{args.version}/）")
        return 1 if links else 0

    rep, ver_dir, fatal = run(root, args.version)
    if fatal:
        if args.json:
            print(json.dumps({"ok": False, "fatal": fatal}, ensure_ascii=False))
        else:
            print(f"❌ {fatal}", file=sys.stderr)
        return 2

    payload = {
        "ok": not rep.errors,
        "version": args.version,
        "dir": str(ver_dir.relative_to(root)),
        "errors": rep.errors,
        "warns": rep.warns,
        "notes": rep.notes,
        "counts": {"error": len(rep.errors), "warn": len(rep.warns), "info": len(rep.notes)},
        "yaml_strict": _HAS_YAML,
        "visibility": rep.visibility,
        "visibility_policy": getattr(rep, "visibility_state", {}).get("policy"),
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"📦 约定 37 双轨部署基线校验 — docs/deployment/{args.version}/")
        for level, items, icon in (("ERROR", rep.errors, "❌"),
                                   ("WARN", rep.warns, "⚠️"),
                                   ("INFO", rep.notes, "ℹ️")):
            for it in items:
                print(f"  {icon} [{it['check']}] {it['msg']}")
        print(f"\n  合计：{len(rep.errors)} ERROR / {len(rep.warns)} WARN / {len(rep.notes)} INFO")
        if rep.errors:
            print(runtime_text('  → 有 ERROR，本版全量基线不可发布；逐条修复后重跑（判据见 __AIDP_HOME__/reference/约定细则-5.md）', __file__))
        else:
            print("  🎉 无 ERROR")
    return 1 if rep.errors else 0


if __name__ == "__main__":
    sys.exit(main())
