#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
check_money_field.py — 货币金额字段整数化合规扫描

对照 dev-logic-architect SKILL「💰 货币金额字段设计规则」与质量检查清单维度 17,
扫描详细设计文档(.md)中的 SQL DDL,识别疑似金额字段并核验:
  1. 类型必须是 BIGINT(或 64 位整数等价类型)
  2. COMMENT 必须含"单位:..."声明
  3. 严禁 FLOAT/DOUBLE/REAL 浮点类型
  4. DECIMAL/NUMERIC 视为"降级",需同章节内有降级理由文字
  5. 涉及货币/积分等资金流动的设计须配独立「收支明细表」(L1 缺表 / L2 缺列 / L3 逻辑删除列 / L4 未声明只增不改不删;
     跨文件聚合;```sql 围栏的 CREATE TABLE 与 Markdown 字段表格两种写法都解析,多册设计请传目录)

用法:
    python check_money_field.py <详细设计文档或目录> [--json]

退出码:0 = 通过 / N/A 跳过(`--json` 的 `skipped: true`,⛔ 不等于通过);1 = 有问题(含只有 Important);
        2 = 入参或环境错(路径不存在 / 目录内没有 .md / 文件读不出来)。

仅依赖 Python 3.8+ 标准库。
"""

import argparse
import json
import re
import sys
from pathlib import Path

# 疑似金额字段识别(中英文关键词,与维度 17 检查项保持一致)
MONEY_COMMENT_KEYWORDS_CN = [
    "金额", "价格", "余额", "收入", "支出", "费用", "费率", "工资",
    "佣金", "折扣", "退款", "充值", "提现", "抵扣", "应付", "实付",
    "税", "补贴", "奖金", "保证金", "押金", "利息", "贷款",
]
MONEY_FIELD_KEYWORDS_EN = [
    "amount", "price", "balance", "cost", "fee", "salary", "discount",
    "refund", "payment", "total", "subtotal", "revenue", "profit",
    "tax", "bonus", "deposit", "interest", "loan", "charge", "commission",
]
# 字段名误报排除(明显非金额)
EXCLUDE_FIELD_PATTERNS = [
    re.compile(r"^(id|.*_id)$", re.IGNORECASE),
    re.compile(r"^count_.+|.+_count$", re.IGNORECASE),
    re.compile(r"^(create|update|delete)_(time|by|at)$", re.IGNORECASE),
]

# 整数类型(合规)
INTEGER_TYPES = {"BIGINT", "INT8", "LONG", "INT64", "NUMBER(19,0)", "NUMBER(19)"}
# 浮点类型(严禁)
FLOAT_TYPES = {"FLOAT", "DOUBLE", "REAL", "DOUBLE PRECISION"}
# 降级类型(需理由)
DECIMAL_TYPES_PATTERN = re.compile(r"^(DECIMAL|NUMERIC|NUMBER)\s*\(", re.IGNORECASE)
# 32 位整数(对金额不够,警告)
INT32_TYPES = {"INT", "INTEGER", "INT4", "MEDIUMINT", "SMALLINT", "TINYINT"}

UNIT_PATTERN = re.compile(r"单位\s*[:：]")

# Markdown 中 ```sql 代码块匹配
SQL_BLOCK_PATTERN = re.compile(
    r"(?:```|~~~)sql\s*\n(.*?)\n(?:```|~~~)",
    re.DOTALL | re.IGNORECASE,
)

# CREATE TABLE 表头(仅定位表名与表体起始括号;表体改用括号配对提取)
CREATE_TABLE_HEAD_PATTERN = re.compile(
    r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[`\"\[]?(\w+)[`\"\]]?\s*\(",
    re.IGNORECASE,
)


def iter_create_tables(sql_text):
    """逐表产出 (表名, 表体, CREATE 起始偏移)。

    表体用括号配对(并跳过引号内字符)定位真正的结束括号,避免列内
    `VARCHAR(20) COMMENT '...'` 这类「) 紧跟 COMMENT」把表体提前截断——
    旧的非贪婪正则会在第一个「) 紧跟 COMMENT」处收尾,漏掉其后所有字段与索引,
    使维度检查静默失效(可空列 + 行内 COMMENT 是最常见的触发写法)。
    """
    for m in CREATE_TABLE_HEAD_PATTERN.finditer(sql_text):
        name = m.group(1)
        open_idx = m.end() - 1  # 表体起始 '(' 下标
        depth = 0
        quote = None
        for j in range(open_idx, len(sql_text)):
            c = sql_text[j]
            if quote is not None:
                if c == quote:
                    quote = None
                continue
            if c in ("'", '"', "`"):
                quote = c
            elif c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
                if depth == 0:
                    yield name, sql_text[open_idx + 1:j], m.start()
                    break

# 字段定义行匹配:字段名 类型(...) 修饰 COMMENT '...'
FIELD_LINE_PATTERN = re.compile(
    r"^\s*[`\"]?(\w+)[`\"]?\s+"  # 字段名
    r"([A-Z][A-Z0-9_]*(?:\s*\([^)]*\))?(?:\s+UNSIGNED)?)"  # 类型
    r"(.*?)"  # 中间修饰
    r"(?:COMMENT\s+['\"]([^'\"]*)['\"])?"  # COMMENT
    r"\s*,?\s*$",
    re.IGNORECASE,
)


def is_excluded_field(field_name):
    for p in EXCLUDE_FIELD_PATTERNS:
        if p.match(field_name):
            return True
    return False


def _tokenize_field_name(field_name):
    """拆分 snake_case 与 camelCase 为小写词元,供整词匹配,避免子串误命中
    (如 fee∈coffee、tax∈syntax/taxonomy、cost∈costume)"""
    s = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", field_name)  # camelCase → snake
    return [t for t in re.split(r"[_\s]+", s.lower()) if t]


def looks_like_money(field_name, comment):
    tokens = _tokenize_field_name(field_name)
    for kw in MONEY_FIELD_KEYWORDS_EN:
        if kw in tokens:  # 整词匹配,不再用子串(子串会把 coffee/syntax 误判为金额字段)
            if is_excluded_field(field_name):
                return False
            return True
    if comment:
        for kw in MONEY_COMMENT_KEYWORDS_CN:
            if kw in comment:
                if is_excluded_field(field_name):
                    return False
                return True
    return False


def classify_type(raw_type):
    t = raw_type.strip().upper()
    base = re.split(r"[\s(]", t, maxsplit=1)[0]
    if base in INTEGER_TYPES or t in INTEGER_TYPES:
        return "INTEGER_OK"
    if base in FLOAT_TYPES or t in FLOAT_TYPES:
        return "FLOAT_FORBIDDEN"
    if DECIMAL_TYPES_PATTERN.match(t):
        return "DECIMAL_NEEDS_REASON"
    if base in INT32_TYPES:
        return "INT32_RISK"
    return "UNKNOWN"


# 降级理由关键词。⚠️ 刻意**不含**「沿用 / 保持一致 / 兼容」这三个泛词：
#    核心原则 12 **强制要求** A.3 写「📜 历史 SQL 风格沿用说明」，其标准措辞必含它们，
#    于是任何合规设计文档都自带一张"金额降级通行证"——实测一份全文无任何金额降级理由、
#    只有历史 SQL 沿用说明的文档，DECIMAL 字段被判 0 问题、rc=0（假绿灯）。
#    要表达"沿用已有金额约定"请写「已有项目金额沿用 DECIMAL」等**金额语境共现**的措辞。
DOWNGRADE_KEYWORDS = ["遗留", "对接", "降级", "外部银行", "统计快照", "ISO 标准 2 位",
                      "已有表", "现有约定", "已有项目"]
# 金额**业务**语境词。⚠️ 刻意不含 DECIMAL / BIGINT —— 那是类型名，任何金额 DDL 里必然出现，
#    放进来会让「共现」条件形同虚设（实测：泛词只要落在表附近就通行，假绿灯照旧）。
MONEY_CTX_RE = re.compile(r"金额|money|amount|price|fee|balance|余额|价格|费用|单位\s*[:：]?\s*分",
                          re.IGNORECASE)
WEAK_KEYWORDS = ["沿用", "保持一致", "兼容"]


def has_downgrade_reason(file_text, table_name, field_name, scope_range=None):
    """判断该字段是否已写明金额类型降级理由。

    ⚠️ 窗口必须**限定在该字段所属表的 DDL 段内**，不能用 file_text.find(field_name) 取全文首次
       出现——同名字段跨表串味：`rpt_snapshot.amount` 写了合法降级理由，`biz_order.amount`
       什么都没写，全文 find 命中前者的窗口，后者被判合规（实测 rc=0，假绿灯）。
       这与 check_lock_strategy.py 已踩过并写进注释的两个假绿灯同类，勿改回全文 find。
    """
    # 先把窗口收敛到该表的 DDL 段
    scope = file_text
    if scope_range is not None:
        # Markdown 字段表:窗口 = 表上方最近标题 → 表尾(再延 400 字,遇下一个标题截止)。
        # ⛔ 不得退回「全文首次出现」——同名字段(amount)跨表会借用别张表的降级理由(假绿)。
        scope = file_text[scope_range[0]:scope_range[1]]
    elif table_name:
        tm = re.search(r"CREATE\s+TABLE\s+`?" + re.escape(str(table_name)) + r"`?",
                       file_text, re.IGNORECASE)
        if tm:
            nxt = re.search(r"CREATE\s+TABLE\s+", file_text[tm.end():], re.IGNORECASE)
            end = tm.end() + (nxt.start() if nxt else len(file_text) - tm.end())
            # ⚠️ 窗口起点回退到 DDL **上方最近的 markdown 标题行**，而不是固定字数（2026-08-22 复审修正）。
            #    · 「不向前扩展」会误伤合规写法：checklist 检查项 17 明写降级理由可写在
            #      「该表所在**章节**」，而设计文档的常规排布正是「### rpt_daily_snapshot 表 /
            #      本表为统计快照，金额降级为 DECIMAL / ```sql CREATE TABLE …」——理由在 DDL 之上。
            #    · 「向前固定 300 字」又会跨到上一张表的说明段（跨表串味假绿灯）。
            #    回退到最近标题正好两头都对：同章节的说明覆盖得到，而上一张表的说明位于
            #    **它自己的标题之后、本标题之前**，被标题天然隔开。
            #    ⚠️ 用 MULTILINE 行首锚定，不要写成 rfind("\n#")——那样**文件首行就是标题**时
            #    （`### xxx 表` 在第 1 行，前面没有换行）匹配不到，窗口退化回"不向前扩展"。
            heads = [m.start() for m in re.finditer(r"^#{1,6}\s", file_text[:tm.start()], re.M)]
            start = heads[-1] if heads else 0
            scope = file_text[start: min(len(file_text), end + 400)]
    idx = scope.find(field_name)
    if idx < 0:
        return False
    window = scope[max(0, idx - 500): idx + 500]
    if any(k in window for k in DOWNGRADE_KEYWORDS):
        return True
    # 泛词须与金额业务词**同行**共现，避免被「历史 SQL 风格沿用说明」自我洗白。
    # 同行是必要的：整窗口共现太松——DDL 里本就有金额字段，说明段里本就有"沿用"，
    # 二者在窗口内必然同时存在，等于不设条件。
    for ln in window.splitlines():
        if any(k in ln for k in WEAK_KEYWORDS) and MONEY_CTX_RE.search(ln):
            return True
    return False


def scan_file(path):
    text = path.read_text(encoding="utf-8", errors="replace")
    issues = []
    money_fields = []

    # === 模式 1: 扫描 SQL DDL 代码块 ===
    for sql_match in SQL_BLOCK_PATTERN.finditer(text):
        sql = sql_match.group(1)
        for table_name, body, _ in iter_create_tables(sql):
            for raw_line in body.splitlines():
                line = raw_line.strip().rstrip(",")
                if not line or line.startswith("--") or line.upper().startswith(
                    ("PRIMARY KEY", "KEY ", "INDEX ", "UNIQUE", "CONSTRAINT", "FOREIGN")
                ):
                    continue
                m = FIELD_LINE_PATTERN.match(line)
                if not m:
                    continue
                field_name, raw_type, _modifiers, comment = m.groups()
                comment = comment or ""
                if not looks_like_money(field_name, comment):
                    continue

                category = classify_type(raw_type)
                has_unit = bool(UNIT_PATTERN.search(comment)) if comment else False
                entry = {
                    "file": str(path),
                    "table": table_name,
                    "field": field_name,
                    "type": raw_type.strip(),
                    "comment": comment,
                    "category": category,
                    "has_unit_declaration": has_unit,
                    "source": "DDL",
                }
                money_fields.append(entry)
                _check_entry(entry, text, table_name, field_name, issues)

    # === 模式 2: 扫描 Markdown 字段表格(与收支明细表共用 _parse_md_tables 一套解析器) ===
    _scan_markdown_tables(text, path, money_fields, issues)

    # 同一张表既有 DDL 又有字段说明表(主流写法)时,同一字段同一违规只报一次
    seen_i, uniq_i = set(), []
    for it in issues:
        k = (str(it["table"]).lower(), str(it["field"]).lower(), it["rule"])
        if k not in seen_i:
            seen_i.add(k)
            uniq_i.append(it)
    seen_f, uniq_f = set(), []
    for it in money_fields:
        k = (str(it["table"]).lower(), str(it["field"]).lower(), str(it["type"]).upper())
        if k not in seen_f:
            seen_f.add(k)
            uniq_f.append(it)
    return uniq_f, uniq_i


def _check_entry(entry, text, table_name, field_name, issues, scope_range=None):
    """对单个金额字段条目执行合规检查"""
    category = entry["category"]
    raw_type = entry["type"]
    has_unit = entry["has_unit_declaration"]

    if category == "FLOAT_FORBIDDEN":
        issues.append({
            **entry,
            "severity": "Critical",
            "rule": "禁止浮点类型存储金额",
            "hint": "改为 BIGINT 按最小货币单位存储",
        })
    elif category == "DECIMAL_NEEDS_REASON":
        if not has_downgrade_reason(text, table_name, field_name, scope_range):
            issues.append({
                **entry,
                "severity": "Critical",
                "rule": "DECIMAL 金额字段需标注降级理由",
                "hint": "改为 BIGINT 单位:分;或在章节内显式标注降级理由(遗留系统/统计快照)",
            })
    elif category == "INT32_RISK":
        issues.append({
            **entry,
            "severity": "Important",
            "rule": "32 位整数金额字段有溢出风险",
            "hint": f"将 {raw_type} 改为 BIGINT",
        })
    elif category == "INTEGER_OK" and not has_unit:
        issues.append({
            **entry,
            "severity": "Important",
            "rule": "金额字段 COMMENT 缺单位声明",
            "hint": "COMMENT 增加 '单位:分(CNY)' 或 '单位:对应币种最小单位'",
        })


def _scan_markdown_tables(text, path, money_fields, issues):
    """扫描 Markdown 字段表格(如 | 字段名 | 类型 | 说明 |)里的金额字段。
    与收支明细表(L1~L4)共用 _parse_md_tables——两套解析器会在围栏/转义竖线/列名变体上各自漂移。"""
    for tb in _parse_md_tables(text):
        for tname, field_name, raw_type, comment in tb["rows"]:
            if not looks_like_money(field_name, comment):
                continue
            table_name = tname or tb["ident"] or tb["label"] or "(markdown表格)"
            category = classify_type(raw_type)
            has_unit = bool(UNIT_PATTERN.search(comment)) if comment else False
            entry = {
                "file": str(path),
                "table": table_name,
                "field": field_name,
                "type": raw_type,
                "comment": comment,
                "category": category,
                "has_unit_declaration": has_unit,
                "source": "MarkdownTable",
            }
            money_fields.append(entry)
            _check_entry(entry, text, table_name, field_name, issues, scope_range=tb["scope"])


def _find_col(headers, keywords):
    """在表头列表中找关键词所在列:先整格相等(「字段名」优先于「字段类型」里的「字段」),再子串。"""
    for idx, h in enumerate(headers):
        if h in keywords:
            return idx
    for idx, h in enumerate(headers):
        for kw in keywords:
            if kw in h:
                return idx
    return -1


# ───────── 收支明细表(核心原则 11 子项:货币/积分类数据必须配独立流水表,便于审计)─────────
# 规则编号:L1 缺表(Important)/ L2 缺必备列(Critical)/ L3 含逻辑删除列(Important)/ L4 未声明只增不改不删(Important)。
# 触发信号:数值列的字段名词元/COMMENT 命中「资金流动」语义(余额/充值/积分/点券/退款/支付…)。
# ⛔ 刻意不含 price/标价/折扣 等纯展示金额——它们不产生收支,纳入会让商品表满屏假红;
# ⛔ 状态/标志/类型/ID 类列(is_paid、refund_status、coupon_id、pay_type)虽名含资金词却不承载金额,须排除,
#    且 TINYINT/SMALLINT 不算资金列(它们几乎都是枚举/标志),否则每张订单表都被判「缺流水表」。
LEDGER_SIGNAL_EN = {"balance", "recharge", "withdraw", "points", "point", "coupon", "wallet",
                    "refund", "paid", "credit", "deposit"}
LEDGER_SIGNAL_CN = ["余额", "充值", "提现", "积分", "点券", "代币", "储值", "钱包", "退款",
                    "实付", "支付", "押金", "保证金"]
NUMERIC_TYPE_RE = re.compile(r"^(BIGINT|INT|INTEGER|INT4|INT8|MEDIUMINT|DECIMAL|NUMERIC|NUMBER|"
                             r"FLOAT|DOUBLE|REAL|LONG)\b", re.IGNORECASE)
# 末尾词元落在此集合 = 标识/状态/标志类列,不承载金额
NON_AMOUNT_TAIL = {"id", "ids", "uid", "status", "state", "type", "flag", "count", "num", "no", "code",
                   "time", "at", "by", "name", "desc", "url", "enable", "enabled", "mode", "kind"}
LEDGER_NAME_RE = re.compile(r"ledger|journal|txn|transaction|trans_|_flow|flow_|_record|_detail|_bill|statement|"
                            r"_log|log_|history|_change|流水|明细",
                            re.IGNORECASE)
# 必备列组:(显示名, 词元规则, COMMENT 关键词)。词元规则 = 若干「词元集合元组」,任一元组的各集合都与字段词元相交即命中。
# ⛔ 来源/目标用户必须带「用户」类共现词元(from+user),不得只靠 from/source/to/target:
#    source/to_status 这类列会让缺来源用户、目标用户的流水表整表假绿。
# ⛔ biz_no 的 biz 不能算「业务类型」,须与 type/kind/category 共现(否则缺业务类型也假绿)。
_USER = {"user", "uid", "account", "member", "customer", "wallet"}
LEDGER_GROUPS = [
    ("来源用户", [({"payer", "sender"},), ({"from", "src", "source"}, _USER)], ["来源用户", "付款方", "出资方", "转出"]),
    ("目标用户", [({"payee", "receiver", "beneficiary"},), ({"to", "dst", "target"}, _USER)], ["目标用户", "收款方", "受益方", "转入"]),
    ("收支方向", [({"direction", "io", "income", "expense", "inout"},)], ["收支方向", "收入支出"]),
    ("金额", [({"amount", "points", "money"},)], ["金额", "积分", "点券"]),
    ("变动后余额", [({"balance"}, {"after", "post", "snapshot", "new"})], ["变动后余额", "变动后", "余额快照"]),
    ("来源/业务类型", [({"biz", "business", "origin", "source"}, {"type", "kind", "category"}), ({"reason"},)], ["业务类型", "业务来源", "来源类型", "事由"]),
    ("渠道", [({"channel"},)], ["渠道"]),
    ("获得方式", [({"grant", "gift", "acquire", "obtain", "nature"},)], ["赠送", "人工充值", "获得方式", "资金性质"]),
    ("操作人", [({"operator"},), ({"create", "created"}, {"by"})], ["操作人"]),
    ("关联业务单号", [({"no", "ref", "trace"},)], ["业务单号", "关联单号", "流水号"]),
    ("发生时间", [({"occur", "trade", "time"},)], ["发生时间", "交易时间"]),
]
# 判定「这张表就是收支明细表」时只数这几组——金额/业务单号/时间是任何明细表都有的通用列,
# 只靠它们凑够 3 组会把 order_detail 之类整表误认成流水表并判 Critical 缺列。
LEDGER_DISTINCTIVE = {"来源用户", "目标用户", "收支方向", "变动后余额", "获得方式"}
LEDGER_SOFT_DELETE_RE = re.compile(r"^(is_)?(deleted|del|del_flag|delete_flag|is_delete|deleted_at|delete_time|deleted_time)$",
                                   re.IGNORECASE)
# 「只增」后不得接「加」(「只增加一个字段」不是声明);「不可修改」只在表名附近才算(见 _declares_append_only)
APPEND_ONLY_RE = re.compile(r"只(追加|增不改|增(?!加))|append[- ]?only|不(可|得|允许)(修改|更新|删除)|不修改不删除")
LEDGER_WAIVER_RE = re.compile(r"(沿用|复用|已有|既有)[^\n]{0,12}收支明细表[^\n]{0,60}[A-Za-z_]{3,}|"
                              r"收支明细表[^\n]{0,8}(不适用|豁免)[^\n]{0,40}(因|理由|原因)")


IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}")
FENCE_OPEN_RE = re.compile(r"^\s*(`{3,}|~{3,})(.*)$")
MD_SEP_RE = re.compile(r"^(?=[^|]*\|)[\s:|-]*-[\s:|-]*$")  # 须含竖线与至少一个 -;末尾竖线可省(GFM)


def _split_cells(row):
    """GFM 单元格切分:去首个 |、去末尾**未转义**的 |(可省),再按未转义的 | 切列;`\\|` 还原为 |。"""
    r = row.strip()
    if r.startswith("|"):
        r = r[1:]
    if r.endswith("|") and not r.endswith("\\|"):
        r = r[:-1]
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", r)]


def _fenced_lines(plain):
    """逐行标记是否落在代码围栏内。开闭须同一字符(``` 不被 ~~~ 关闭)、闭合长度 ≥ 开启长度;
    ⛔ 找不到闭合的开启行**不当围栏**(忘闭合不得让其后整份设计对本门隐形——假绿);
    与 SQL_BLOCK_PATTERN 一致:没有闭合就不成块。"""
    mask = [False] * len(plain)
    i = 0
    while i < len(plain):
        m = FENCE_OPEN_RE.match(plain[i])
        if m and not (m.group(1)[0] == "`" and "`" in m.group(2)):
            ch, n = m.group(1)[0], len(m.group(1))
            close = re.compile(r"^\s*" + re.escape(ch) + "{" + str(n) + r",}\s*$")
            j = next((k for k in range(i + 1, len(plain)) if close.match(plain[k])), -1)
            if j > 0:
                for k in range(i, j + 1):
                    mask[k] = True
                i = j + 1
                continue
        i += 1
    return mask


def _pick_ident(label):
    """标题里的表名标识符:优先 snake_case(含 _),其次非全大写(跳过 DDL/API 这类缩写),最后取第一个。"""
    ids = IDENT_RE.findall(label)
    for pred in (lambda x: "_" in x, lambda x: not x.isupper()):
        for x in ids:
            if pred(x):
                return x
    return ids[0] if ids else ""


def _heading_above(lines, start_idx, fenced):
    """表头上方最近的标题行 → (标识符, 标题文本, 标题行号);找不到 → ("", "", None)。
    只数「非空且不在围栏内」的 5 行(「标题 → DDL 围栏 → 字段说明表」是常见排布,围栏不占名额);
    ⛔ 遇到别的表格行即停——否则第二张表会继承第一张表的标题,被当成同名/同类表。"""
    seen = 0
    for j in range(start_idx, -1, -1):
        if fenced[j] or not lines[j].strip():
            continue
        if lines[j].lstrip().startswith("|"):
            break
        m = re.match(r"^\s*#{1,6}\s+(.*\S)", lines[j])
        if m:
            label = m.group(1).strip()
            return _pick_ident(label), label, j
        seen += 1
        if seen >= 5:
            break
    return "", "", None


def _parse_md_tables(text):
    """唯一的 Markdown 字段表解析器(金额字段扫描与收支明细表 L1~L4 共用)。
    → [{"ident","label","rows":[(表名列,字段,类型,说明)],"span":(起,止),"scope":(起,止)}]
    ⛔ 代码围栏内的表格不采集:模板/示例表不属于本设计,采进来会让示例触发「缺收支明细表」。
    只认含「字段」「类型」两列的表(列名变体见 _find_col 的关键词);缺类型列的表不解析。"""
    lines = text.splitlines(keepends=True)
    offs, pos = [], 0
    for ln in lines:
        offs.append(pos)
        pos += len(ln)
    plain = [ln.rstrip("\r\n") for ln in lines]
    fenced = _fenced_lines(plain)
    out, i = [], 0
    while i < len(plain):
        if fenced[i] or not plain[i].lstrip().startswith("|"):  # 首列可能是「表名」,不能再要求首格含「字段」
            i += 1
            continue
        if i + 1 >= len(plain) or fenced[i + 1] or not MD_SEP_RE.match(plain[i + 1].strip()):
            i += 1
            continue
        headers = [h.lower() for h in _split_cells(plain[i])]
        f_col = _find_col(headers, ["字段名", "字段", "field", "column", "列名"])
        t_col = _find_col(headers, ["数据类型", "字段类型", "类型", "type"])
        d_col = _find_col(headers, ["说明", "描述", "备注", "注释", "comment", "description", "含义"])
        n_col = _find_col(headers, ["表名", "table", "所属表"])
        if d_col in (f_col, t_col):
            d_col = -1
        head_i = i
        i += 2
        raw_rows = []
        while i < len(plain) and not fenced[i] and plain[i].strip().startswith("|"):
            raw_rows.append(_split_cells(plain[i]))
            i += 1
        if f_col < 0 or t_col < 0 or f_col == t_col:
            continue
        rows = []
        for cells in raw_rows:
            if len(cells) <= max(f_col, t_col):
                continue
            field = re.sub(r"[`\"\[\]]", "", cells[f_col]).strip()
            ftype = re.sub(r"[`\"]", "", cells[t_col]).strip()
            if not field or not ftype:
                continue
            comment = cells[d_col] if 0 <= d_col < len(cells) else ""
            tname = re.sub(r"[`\"]", "", cells[n_col]).strip() if 0 <= n_col < len(cells) else ""
            rows.append((tname, field, ftype, comment))
        if not rows:
            continue
        ident, label, h_idx = _heading_above(plain, head_i - 1, fenced)
        end = offs[i - 1] + len(lines[i - 1])
        lo = offs[head_i if h_idx is None else h_idx]
        nxt = re.search(r"^#{1,6}\s", text[end:end + 400], re.M)  # 降级理由窗口:延 400 字,遇下一标题截止
        hi = end + (nxt.start() if nxt else min(400, len(text) - end))
        out.append({"ident": ident, "label": label, "rows": rows,
                    "span": (offs[max(0, head_i - 5)], end), "scope": (lo, hi)})
    return out


def _collect_md_tables(text):
    """Markdown 字段表格 → [(表名, [(字段, 类型, 说明)], [(起, 止)], 标题)]。
    表名优先取「表名」列,其次标题里的标识符(`### 钱包表 wallet` → wallet),都没有才退回标题文本。"""
    out = []
    for tb in _parse_md_tables(text):
        groups = {}
        for tname, field, ftype, comment in tb["rows"]:
            groups.setdefault(tname or tb["ident"] or tb["label"] or "(markdown表格)", []).append((field, ftype, comment))
        for name, cols in groups.items():
            out.append((name, cols, [tb["span"]], tb["label"]))
    return out


def collect_tables(path):
    """返回 (全文, [(表名, [(字段, 类型, comment)], [(块起, 块止)...], 标题)]);
    解析 ```sql 围栏里的 CREATE TABLE **与** Markdown 字段表格(两条写法等价,下游设计文档以后者为主流)。
    ⚠️ 同名表(忽略大小写)合并:设计常「DDL + 字段说明表」并写同一张表,不合并会让 L2/L3/L4 同一违规报两遍、
    且 DDL 缺的列在字段说明表里补齐时仍被判缺列;列取并集,声明落点(span)取各处并集。"""
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    raw = []
    for blk in SQL_BLOCK_PATTERN.finditer(text):
        for name, body, _ in iter_create_tables(blk.group(1)):
            cols = []
            for line in body.splitlines():
                m = FIELD_LINE_PATTERN.match(line)
                if m:
                    cols.append((m.group(1), m.group(2), m.group(4) or ""))
            raw.append((name, cols, [blk.span()], ""))
    raw.extend(_collect_md_tables(text))
    out, idx = [], {}
    for name, cols, spans, label in raw:
        key = name.lower()
        if name == "(markdown表格)" or key not in idx:
            idx[key] = len(out)
            out.append((name, list(cols), list(spans), label))
            continue
        _, c0, s0, l0 = out[idx[key]]
        have = {f.lower() for f, _, _ in c0}
        c0.extend(c for c in cols if c[0].lower() not in have)
        s0.extend(spans)
        out[idx[key]] = (out[idx[key]][0], c0, s0, l0 or label)
    return text, out


def _group_hit(group, field, comment):
    _, rules, kws = group
    toks = set(_tokenize_field_name(field))
    return any(all(toks & s for s in alt) for alt in rules) or any(k in comment for k in kws)


def _is_ledger(name, cols, label=""):
    if not (LEDGER_NAME_RE.search(name) or LEDGER_NAME_RE.search(label)):
        return False
    hits = [g[0] for g in LEDGER_GROUPS if any(_group_hit(g, f, c) for f, _, c in cols)]
    return len(LEDGER_DISTINCTIVE & set(hits)) >= 2 and len(hits) >= 3


def _has_signal(cols):
    for f, t, c in cols:
        if not NUMERIC_TYPE_RE.match(t.strip()):
            continue
        toks = _tokenize_field_name(f)
        if not toks or toks[-1] in NON_AMOUNT_TAIL or toks[0] in ("is", "has") or is_excluded_field(f):
            continue
        if set(toks) & LEDGER_SIGNAL_EN or any(k in c for k in LEDGER_SIGNAL_CN):
            return f
    return None


def _declares_append_only(text, name, spans):
    """声明必须落在表附近:该表任一落点(DDL 围栏 / Markdown 字段表)前后一小段,或某一提到表名的行里。
    ⛔ 不得整文件 search——同文件任一处的「不可修改」(如某字段说明)都会让流水表假绿。"""
    if isinstance(spans, tuple):
        spans = [spans]
    for lo, hi in spans:
        if APPEND_ONLY_RE.search(text[max(0, lo - 300):hi + 400]):
            return True
    low = name.lower()
    return any(low in ln.lower() and APPEND_ONLY_RE.search(ln) for ln in text.splitlines())


def check_ledger(per_file, single_file=False):
    """per_file: [(path, text, tables)] → issues。跨文件聚合:流水表可落在任一文件。"""
    issues = []

    def mk(sev, path, table, rule, hint):
        return {"severity": sev, "file": str(path), "table": table, "field": "-", "type": "-",
                "rule": rule, "hint": hint, "comment": ""}

    ledgers, triggers = [], []
    for path, text, tables in per_file:
        for name, cols, span, label in tables:
            if _is_ledger(name, cols, label):
                ledgers.append((path, text, name, cols, span))
            else:
                f = _has_signal(cols)
                if f:
                    triggers.append((path, name, f))
    for path, text, name, cols, span in ledgers:  # span = 该表全部落点列表
        missing = [g[0] for g in LEDGER_GROUPS if not any(_group_hit(g, f, c) for f, _, c in cols)]
        if missing:
            issues.append(mk("Critical", path, name, "L2 收支明细表缺列: " + "、".join(missing),
                             "收支明细表必备:来源用户/目标用户/收支方向/金额/变动后余额/来源·业务类型/渠道/获得方式(赠送·人工充值·现金充值)/操作人/关联业务单号/发生时间"))
        if any(LEDGER_SOFT_DELETE_RE.match(f) for f, _, _ in cols):
            issues.append(mk("Important", path, name, "L3 收支明细表必须只增不改不删:出现逻辑删除列",
                             "流水表去掉逻辑删除列;冲正用反向流水,不得改旧行"))
        if not _declares_append_only(text, name, span):
            issues.append(mk("Important", path, name, "L4 收支明细表未声明只增不改不删",
                             "在该表说明处写明 append-only:只追加、冲正走反向流水、禁止 UPDATE/DELETE"))
    if triggers and not ledgers:
        waived = any(LEDGER_WAIVER_RE.search(text) for _, text, _ in per_file)
        if not waived:
            path, name, f = triggers[0]
            scope = "(单文件模式只在本文件内找收支明细表;设计已拆多册时请传目录以跨文件聚合)" if single_file else ""
            issues.append(mk("Important", path, name,
                             f"L1 涉及货币/积分等资金数据(如 {name}.{f} 等 {len(triggers)} 张表)却缺独立收支明细表",
                             "补一张与业务弱耦合的收支明细表(只增不改不删,来源/目标用户、方向、渠道、赠送或人工充值等);已有则写「沿用既有收支明细表 <表名>」" + scope))
    return issues


def iter_targets(target):
    p = Path(target)
    if p.is_file():
        if p.suffix.lower() == ".md":
            yield p
        return
    if not p.is_dir():
        return
    for md in p.rglob("*.md"):
        if any(part.startswith(".") for part in md.parts):
            continue
        yield md


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("target", help="详细设计 .md 文件或目录")
    parser.add_argument("--json", action="store_true", help="JSON 输出供 Agent 解析")
    args = parser.parse_args()

    if not Path(args.target).exists():  # 路径写错时显式报错,避免静默 0 文件→误判"全部合规"
        print(f"错误: 路径不存在: {args.target}", file=sys.stderr)
        sys.exit(2)

    all_fields, all_issues = [], []
    files_scanned = 0
    per_file = []
    for path in iter_targets(args.target):
        files_scanned += 1
        fields, issues = scan_file(path)
        all_fields.extend(fields)
        all_issues.extend(issues)
        text, tables = collect_tables(path)
        per_file.append((path, text, tables))
    if files_scanned == 0:  # 空目录/无 .md = 路径多半传错,⛔ 不可当「全部合规」exit 0(整档硬门静默消失)
        print(f"错误: 未找到任何 .md 文件: {args.target}", file=sys.stderr)
        sys.exit(2)
    all_issues.extend(check_ledger(per_file, single_file=Path(args.target).is_file()))
    # N/A 跳过必须可区分(退出码约定第 3 条):一个金额字段、一张字段表都没识别到 ≠ 「全部合规」
    skipped = not all_fields and not any(tables for _, _, tables in per_file)

    summary = {
        "files_scanned": files_scanned,
        "money_field_count": len(all_fields),
        "issue_count": len(all_issues),
        "critical": sum(1 for i in all_issues if i["severity"] == "Critical"),
        "important": sum(1 for i in all_issues if i["severity"] == "Important"),
        "passed": len(all_issues) == 0,
    }

    if args.json:
        print(json.dumps({
            "skipped": skipped,
            "skip_reason": "未识别到任何金额字段或字段表——⛔ 不得读成通过(金额字段未写成 sql 围栏/Markdown 字段表则本脚本看不到)"
                           if skipped else None,
            "summary": summary,
            "money_fields": all_fields,
            "issues": all_issues,
        }, ensure_ascii=False, indent=2))
        sys.exit(0 if summary["passed"] else 1)

    print(f"扫描文件数: {files_scanned}")
    print(f"识别金额字段: {len(all_fields)}")
    print(f"问题总数: {len(all_issues)} (Critical: {summary['critical']}, Important: {summary['important']})")
    print()
    if skipped:
        print("⏭️  未识别到任何金额字段或字段表——⛔ 不等于通过")
        sys.exit(0)
    if not all_issues:
        print("✅ 全部金额字段合规")
        sys.exit(0)

    for issue in all_issues:
        sev = issue["severity"]
        icon = "🔴" if sev == "Critical" else "🟡"
        print(f"{icon} [{sev}] {issue['file']}")
        print(f"   表 {issue['table']} 字段 {issue['field']} ({issue['type']})")
        print(f"   规则: {issue['rule']}")
        print(f"   建议: {issue['hint']}")
        if issue["comment"]:
            print(f"   现 COMMENT: {issue['comment']}")
        print()
    sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    except OSError as _e:  # 文件读不出来(断链符号链接/无权限)= 环境错,⛔ 不可冒充「检出违规」的 exit 1,也不可静默当通过
        print(f"错误: 读取文件失败 {_e}", file=sys.stderr)
        sys.exit(2)
