#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sql_verify.py — 部署 SQL 逐条验证（约定 37.3-13）+ 替换点统计（约定 37.3-12）。

## 为什么需要

部署 SQL 在「管理工具 / 命令行 / DBeaver / Navicat / JDBC 逐条执行」的客户端里要能直接跑，且参照库上对象已存在时
应**全部无变化**（幂等）。只靠静态检查看不出方言是否真的支持某个写法（例：DM8 下游实测
`ALTER TABLE … DROP CONSTRAINT IF EXISTS` 是语法错误）——要在真库上**按分号拆分逐条执行**，模拟通用客户端。

## ⚠️ 约定 37「全程只读」的明确例外（边界）

`split` / `count` / `status` 是纯离线、只读。**只有 `run` 会连库执行 SQL**，因此：

  1. **缺省关闭**：`deployment.sql_verify.enabled: false`；
  2. **须有授权记录**：`deployment.sql_verify.authorization_source`（project-policy 结构：用户明确选择 + 用户原话 +
     请求标识，与 `execution_policy.authorization_source` 同一口径；由 Agent 在用户明确授权「参照库」后用
     `aidp_config.py sql-verify-authorize` 记录，不要手填）。只开 enabled 没有授权记录 = 未授权，不执行；
  3. **只在用户明确授权的「参照库」执行**，连接信息**只**从环境变量读取（不进配置、不进日志）：
     `AIDP_SQL_VERIFY_DRIVER`（DB-API 模块名，如 dmPython / oracledb / pymysql / psycopg2）与
     `AIDP_SQL_VERIFY_CONNECT`（传给 `driver.connect(**kwargs)` 的 JSON 对象）；
  4. 本脚本**不内置任何数据库驱动**：未安装驱动时给出清晰提示并以退出码 2 结束，不引入硬依赖；
     执行器可插拔（`register_executor()`），默认 `dbapi`；
  5. 含 PL/SQL 块 / 独占一行 `/` 的脚本**拒绝执行**（普通 SQL 拆分不适用，先过 `release_baseline_check` 第 19 项）；
  6. 输出一律打码：连接参数里的口令 / 令牌 / 密钥值，以及 `user:pass@` 形态，在任何输出里都替换为 `***`；
  7. DML（INSERT / UPDATE / DELETE / MERGE）执行后**回滚**；DDL 随数据库自动提交（参照库上对象已存在时应无变化）。

未开启 / 未授权 / 无可用库 → 结果一律按「**未执行（部署前须验证）**」处理，退出码 3，不当作通过。

## 子命令

    sql_verify.py split  FILE_OR_DIR... [--json]         # 离线：语句清单与计数
    sql_verify.py count  FILE... [--json]                # 离线：「其他环境须替换共 N 处」声明 vs 脚本统计
    sql_verify.py status [--root R]                      # 只读：开关 / 授权状态（JSON）
    sql_verify.py run    --version V [--root R] [--scope all|增量|全量] [--executor dbapi] [--json] [--write-note]

`run --write-note` 把结果写进 `docs/deployment/{version}/sql/全量/建表说明.md` 的「SQL 逐条验证」行
（语句总数 / 成功 / 预期内报错 / 意外报错）；未执行同样写「未执行（部署前须验证）」。

退出码：0 = 已执行且无意外报错；1 = 已执行但有意外报错；2 = 用法 / 环境错误（缺驱动、缺连接信息、脚本含块）；
3 = 未开启或未授权（按未执行处理）。
"""
import sys as _aidp_sys
from pathlib import Path as _AidpPath
_aidp_scripts = str(_AidpPath(__file__).resolve().parent)
if _aidp_scripts not in _aidp_sys.path:
    _aidp_sys.path.insert(0, _aidp_scripts)
import argparse
import datetime
import importlib
import json
import os
import re
import sys
from pathlib import Path

import aidp_config
import sql_split

NOTE_HEADING = "SQL 逐条验证"
NOT_RUN_LINE = "- SQL 逐条验证：未执行（部署前须验证）"
EXPECTED_ERROR_KINDS = ("drop_constraint", "add_constraint")          # A2 那类无法幂等的语句：重复执行报错属预期
DML_RE = re.compile(r"^(?:INSERT|UPDATE|DELETE|MERGE|REPLACE)\b", re.I)
_SECRET_KEY_RE = re.compile(r"pass(?:word|wd)?|pwd|secret|token|credential|key", re.I)
_USERINFO_RE = re.compile(r"(://[^/\s:@]+:)[^/\s@]+(@)")


# ── 脚本收集 / 拆分 ─────────────────────────────────────────────────────

def collect_files(paths):
    files = []
    for p in paths:
        p = Path(p)
        if p.is_dir():
            files += sorted(p.glob("*.sql"))
        elif p.is_file():
            files.append(p)
    return files


def split_file(path):
    """→ {"file", "statements": [...], "blocks": find_blocks 结果, "total"}；每条语句补 kind。"""
    text = Path(path).read_text(encoding="utf-8", errors="ignore")
    stmts = sql_split.split_statements(text)
    for st in stmts:
        st["kind"] = sql_split.statement_kind(sql_split.strip_comments(st["text"]))
    blocks = sql_split.find_blocks(text)
    plain = not (blocks["anon"] or blocks["objects"] or blocks["stray_slashes"])
    return {"file": str(path), "statements": stmts, "plain": plain, "blocks": blocks, "total": len(stmts)}


def version_scripts(root, version, scope="all"):
    base = Path(root) / "docs" / "deployment" / version / "sql"
    tracks = ("增量", "全量") if scope == "all" else (scope,)
    files = []
    for t in tracks:
        if (base / t).is_dir():
            files += sorted((base / t).glob("*.sql"))
    return files


def version_statement_total(root, version):
    """版本部署目录下增量 + 全量脚本的语句总数（建表说明里的「语句总数」应与它一致，改脚本后须重验）。"""
    return sum(split_file(f)["total"] for f in version_scripts(root, version, "all"))


# ── 打码 ────────────────────────────────────────────────────────────────

def make_masker(connect):
    secrets = set()
    if isinstance(connect, dict):
        for k, v in connect.items():
            if _SECRET_KEY_RE.search(str(k)) and isinstance(v, (str, int)) and str(v):
                secrets.add(str(v))

    def mask(text):
        text = _USERINFO_RE.sub(r"\1***\2", str(text))
        for s in sorted(secrets, key=len, reverse=True):
            text = text.replace(s, "***")
        return text
    return mask


# ── 执行器（可插拔） ─────────────────────────────────────────────────────

class ExecutorError(Exception):
    """环境类错误（缺驱动 / 缺连接信息 / 连不上）→ 退出码 2。"""


class DbapiExecutor:
    """通用 DB-API 执行器：模块名与 connect 参数来自环境变量；不内置驱动。"""

    def __init__(self, env=None):
        env = os.environ if env is None else env
        driver = (env.get("AIDP_SQL_VERIFY_DRIVER") or "").strip()
        raw = env.get("AIDP_SQL_VERIFY_CONNECT") or ""
        if not driver or not raw:
            raise ExecutorError("缺连接信息：须设置环境变量 AIDP_SQL_VERIFY_DRIVER（DB-API 模块名，如 dmPython / oracledb / "
                                "pymysql / psycopg2）与 AIDP_SQL_VERIFY_CONNECT（传给 connect(**kwargs) 的 JSON 对象）；"
                                "连接信息只从环境变量读取，且只能指向用户授权的「参照库」")
        try:
            self.connect_kwargs = json.loads(raw)
            if not isinstance(self.connect_kwargs, dict):
                raise ValueError("不是 JSON 对象")
        except ValueError as exc:
            raise ExecutorError("AIDP_SQL_VERIFY_CONNECT 不是合法 JSON 对象：%s" % exc)
        self.mask = make_masker(self.connect_kwargs)
        try:
            module = importlib.import_module(driver)
        except ImportError:
            raise ExecutorError("未安装数据库驱动模块 %r：本脚本不内置驱动，请先在运行环境安装（如 pip install %s）后重试；"
                                "没有可用驱动 / 参照库时按「未执行（部署前须验证）」处理" % (driver, driver))
        try:
            self.conn = module.connect(**self.connect_kwargs)
        except Exception as exc:                                          # noqa: BLE001 - 驱动异常类型各异
            raise ExecutorError("连接参照库失败：%s" % self.mask(exc))

    def execute(self, sql):
        cur = self.conn.cursor()
        try:
            cur.execute(sql)
            if cur.description:
                cur.fetchall()
        finally:
            try:
                cur.close()
            except Exception:                                              # noqa: BLE001
                pass

    def rollback(self):
        try:
            self.conn.rollback()
        except Exception:                                                  # noqa: BLE001
            pass

    def close(self):
        try:
            self.conn.close()
        except Exception:                                                  # noqa: BLE001
            pass


_EXECUTORS = {"dbapi": DbapiExecutor}


def register_executor(name, factory):
    """登记执行器：factory() → 带 execute(sql) / rollback() / close() / mask(text) 的对象；连不上抛 ExecutorError。"""
    _EXECUTORS[name] = factory


# ── 校验 / 汇总 ──────────────────────────────────────────────────────────

def run_statements(files_split, executor):
    """逐条执行。→ (details, summary)。"""
    details = []
    mask = getattr(executor, "mask", str)
    for fs in files_split:
        for st in fs["statements"]:
            expected_err = st["kind"] in EXPECTED_ERROR_KINDS
            row = {"file": Path(fs["file"]).name, "index": st["index"], "line": st["start_line"], "kind": st["kind"]}
            try:
                executor.execute(st["text"])
                row["status"] = "ok"
                if DML_RE.match(sql_split.strip_comments(st["text"]).strip()):
                    executor.rollback()
            except Exception as exc:                                       # noqa: BLE001 - 任何 SQL 错误都要如实记录
                executor.rollback()
                row["status"] = "expected_error" if expected_err else "unexpected_error"
                row["error"] = mask(str(exc))[:200]
            details.append(row)
    summary = {"total": len(details),
               "success": sum(1 for d in details if d["status"] == "ok"),
               "expected_errors": sum(1 for d in details if d["status"] == "expected_error"),
               "unexpected_errors": sum(1 for d in details if d["status"] == "unexpected_error")}
    return details, summary


def note_line(summary, executed_at=None):
    """建表说明里的「SQL 逐条验证」行（release_baseline_check 按这个格式解析）。"""
    if summary is None:
        return NOT_RUN_LINE
    return ("- SQL 逐条验证：已执行（语句总数 %d，成功 %d，预期内报错 %d，意外报错 %d；%s）"
            % (summary["total"], summary["success"], summary["expected_errors"], summary["unexpected_errors"],
               executed_at or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")))


NOTE_LINE_RE = re.compile(r"^[-*]?\s*SQL 逐条验证\s*[:：].*$", re.M)
NOTE_NUMS_RE = re.compile(r"语句总数\s*(\d+)\s*[，,]\s*成功\s*(\d+)\s*[，,]\s*预期内报错\s*(\d+)(?:\s*[，,]\s*意外报错\s*(\d+))?")


def write_note(root, version, line):
    """把验证行写进 sql/全量/建表说明.md：已有「SQL 逐条验证」行则原位替换，否则追加一节。"""
    path = Path(root) / "docs" / "deployment" / version / "sql" / "全量" / "建表说明.md"
    if not path.parent.is_dir():
        return None
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    if NOTE_LINE_RE.search(text):
        text = NOTE_LINE_RE.sub(lambda _m: line, text, count=1)
    else:
        text = text.rstrip("\n") + ("\n\n" if text.strip() else "") + "## %s\n\n%s\n" % (NOTE_HEADING, line)
    path.write_text(text, encoding="utf-8")
    return path


# ── 子命令 ──────────────────────────────────────────────────────────────

def cmd_split(args):
    files = collect_files(args.paths)
    if not files:
        print("没有可拆分的 .sql 文件", file=sys.stderr)
        return 2
    res = [split_file(f) for f in files]
    total = sum(r["total"] for r in res)
    if args.json:
        print(json.dumps({"files": [{"file": r["file"], "total": r["total"], "plain": r["plain"],
                                     "statements": [{k: st[k] for k in ("index", "start_line", "end_line", "kind")}
                                                    for st in r["statements"]]} for r in res],
                          "total": total}, ensure_ascii=False, indent=2))
    else:
        for r in res:
            tag = "" if r["plain"] else "（含 PL/SQL 块 / 独占 `/`，普通拆分不适用）"
            print("%s：%d 条语句%s" % (r["file"], r["total"], tag))
        print("语句总数：%d" % total)
    return 0


def cmd_count(args):
    rows, bad = [], False
    for f in collect_files(args.files):
        c = sql_split.count_replacements(Path(f).read_text(encoding="utf-8", errors="ignore"))
        match = c["declared"] is not None and c["actual"] is not None and c["declared"] == c["actual"]
        if c["declared"] is not None and not match:
            bad = True
        rows.append({"file": str(f), "declared": c["declared"], "actual": c["actual"], "counts": c["counts"], "match": match})
    if args.json:
        print(json.dumps({"files": rows}, ensure_ascii=False, indent=2))
    else:
        for r in rows:
            print("%s：声明 %s 处，脚本统计 %s 处%s" % (r["file"], r["declared"], r["actual"], "" if r["match"] or r["declared"] is None else "  ← 不一致"))
    return 1 if bad else 0


def cmd_status(args):
    st = aidp_config.sql_verify(args.root)
    print(json.dumps(st, ensure_ascii=False))
    return 0 if st["status"] == "ready" else 3


def cmd_run(args):
    root = Path(args.root).resolve()
    state = aidp_config.sql_verify(str(root))
    if state["status"] != "ready":
        why = {"off": "deployment.sql_verify.enabled 未开启（缺省关闭）",
               "unauthorized": "已开启但没有用户授权记录（deployment.sql_verify.authorization_source）",
               "invalid": "配置非法：%s" % state.get("error")}[state["status"]]
        msg = "未执行：%s —— 按「未执行（部署前须验证）」处理" % why
        if args.write_note:
            write_note(root, args.version, NOT_RUN_LINE)
        print(json.dumps({"executed": False, "reason": why, "note": NOT_RUN_LINE}, ensure_ascii=False)
              if args.json else msg + "\n" + NOT_RUN_LINE)
        return 3
    files = version_scripts(root, args.version, args.scope)
    if not files:
        print("版本 %s 下没有可验证的 .sql（docs/deployment/%s/sql/）" % (args.version, args.version), file=sys.stderr)
        return 2
    parts = [split_file(f) for f in files]
    blocked = [Path(p["file"]).name for p in parts if not p["plain"]]
    if blocked:
        print("拒绝执行：%s 含 PL/SQL 块 / 独占一行的 `/`，普通 SQL 逐条拆分不适用；先按约定 37.3-11 改写（release_baseline_check 第 19 项）"
              % "、".join(blocked), file=sys.stderr)
        return 2
    try:
        executor = _EXECUTORS[args.executor]()
    except KeyError:
        print("未知执行器 %r（已登记：%s）" % (args.executor, "、".join(sorted(_EXECUTORS))), file=sys.stderr)
        return 2
    except ExecutorError as exc:
        print("无法执行：%s" % exc, file=sys.stderr)
        return 2
    try:
        details, summary = run_statements(parts, executor)
    finally:
        executor.close()
    line = note_line(summary)
    if args.write_note:
        write_note(root, args.version, line)
    if args.json:
        print(json.dumps({"executed": True, "summary": summary, "details": details, "note": line}, ensure_ascii=False, indent=2))
    else:
        for d in details:
            if d["status"] != "ok":
                print("  [%s] %s 第 %d 行（%s）：%s" % (d["status"], d["file"], d["line"], d["kind"], d.get("error", "")))
        print(line)
    return 1 if summary["unexpected_errors"] else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="部署 SQL 逐条验证（约定 37 全程只读的明确例外，缺省关闭）与替换点统计")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("split", help="离线拆分并计数")
    p.add_argument("paths", nargs="+")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("count", help="离线统计替换点并与脚本头声明核对")
    p.add_argument("files", nargs="+")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("status", help="只读：开关与授权状态")
    p.add_argument("--root", default=".")
    p = sub.add_parser("run", help="连参照库逐条执行（仅在开启且已授权时）")
    p.add_argument("--version", required=True)
    p.add_argument("--root", default=".")
    p.add_argument("--scope", default="all", choices=["all", "增量", "全量"])
    p.add_argument("--executor", default="dbapi")
    p.add_argument("--json", action="store_true")
    p.add_argument("--write-note", action="store_true", help="把结果写进 建表说明.md 的「SQL 逐条验证」行")
    args = ap.parse_args(argv)
    if not args.cmd:
        ap.print_help()
        return 2
    return {"split": cmd_split, "count": cmd_count, "status": cmd_status, "run": cmd_run}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
