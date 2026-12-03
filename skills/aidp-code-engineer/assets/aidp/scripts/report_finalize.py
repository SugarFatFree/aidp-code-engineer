#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""report_finalize.py — R-4 报告定稿的**唯一**确定性入口（静态收尾与未收敛终态共用，不依赖 --force-amend）。

顺序（写入顺序不可颠倒）：
  0. 入参校验（写任何文件之前）：`--pass-rate` 须为 0~1 的 JSON 数字或 `null`（未知即 null，不伪造 0）；
     `--outcome` 只能是 `closed` / `unconverged`。
  1. 冻结事实先落进报告 data：`frozen = {build, finalized: true, finalized_at}`，经 emit-report.py
     的正式写入路径（`--patch`，走同一套校验 + `_integrity` 重算 + 台账）随报告保存；
  2. 读回校验报告内冻结事实确已落盘，才进入下一步；
  3. 再经 baseline_edit.py（加锁写，`--baseline` 指定的文件）置 `ai_report_finalized=true`，
     closed 写 `status=closed`；unconverged 保留既有 status，仅冻结报告，不能将未收敛标为成功。
     终态与通过率随报告冻结事实保存，重试不能用新参数改写已冻结结论。

历史定稿报告缺冻结标记（baseline 已 ai_report_finalized、报告内无 frozen）：**不重写报告、不改 baseline**，
如实返回 `legacy_unmarked: true`；重写会让 emit-report 拒绝（或需 --force-amend 留痕），且损失历史。

失败语义：任一步失败非零退出。若只完成第 1 步，报告内冻结事实已生效 → emit-report 仍拒绝覆盖（fail-closed），
重跑本脚本即幂等续完第 3 步；报告已带同 build 冻结事实时第 1 步不重写，只核对并补 baseline。

退出码：0 成功 · 1 入参非法（未写任何文件）· 2 报告 data 不存在 · 3 已有报告冻结事实不可解析
       · 4 冻结事实写入报告失败 · 5 读回校验失败 · 6 baseline 写入失败

用法：report_finalize.py --version V --build B [--kind exec|test] [--outcome closed|unconverged]
      [--pass-rate JSON数字|null] [--finalized-at ISO] [--baseline PATH]
"""
import argparse
import datetime
import importlib.util
import json
import math
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
OUTCOMES = ("closed", "unconverged")


def _emit_module():
    spec = importlib.util.spec_from_file_location("emit_report", os.path.join(HERE, "emit-report.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def parse_pass_rate(raw):
    """→ None（未知，写 null）或 0~1 的有限小数。拒绝 bool / 字符串 / NaN / 无穷 / 越界。"""
    if raw is None or str(raw).strip() == "null":
        return None
    try:
        value = json.loads(raw)
    except ValueError:
        raise ValueError("--pass-rate 须为 JSON 数字（0~1 小数）或 null，收到 %r" % raw)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("--pass-rate 须为有限 JSON 数字，收到 %r" % raw)
    if not 0 <= value <= 1:
        raise ValueError("--pass-rate 须为 0~1 小数（passRate 口径），收到 %r" % raw)
    return value


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", required=True)
    ap.add_argument("--build", required=True)
    ap.add_argument("--kind", default="exec", choices=("exec", "test"))
    ap.add_argument("--outcome", default="closed", choices=OUTCOMES,
                    help="closed=静态收尾/通过；unconverged=连续未收敛冻结（保留原 build status）")
    ap.add_argument("--pass-rate", default="null", help="0~1 的 JSON 数字，或 null（未知；不得填 0 伪造）")
    ap.add_argument("--finalized-at", default="")
    ap.add_argument("--repo-root", default=".")
    ap.add_argument("--reports-root", default="docs/reports")
    ap.add_argument("--baseline", default="memory/.sprint-autopilot-baseline.json")
    args = ap.parse_args(argv)

    # 0. 入参校验先于任何写入
    try:
        pass_rate = parse_pass_rate(args.pass_rate)
    except ValueError as exc:
        print(f"✗ 入参非法，未写报告：{exc}", file=sys.stderr)
        return 1
    baseline = args.baseline if os.path.isabs(args.baseline) else os.path.join(args.repo_root, args.baseline)
    reports_root = os.path.join(args.repo_root, args.reports_root)

    emit = _emit_module()
    cn_dir = emit.KIND_MAP[args.kind][0]
    data_js = os.path.join(reports_root, args.version, cn_dir, "data", args.build + ".js")
    if not os.path.isfile(data_js):
        print(f"✗ 报告 data 不存在，拒绝定稿：{data_js}", file=sys.stderr)
        return 2
    try:
        fact = emit.report_frozen_fact(reports_root, args.version, args.build)
    except ValueError as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 3

    if fact is None:
        finalized, _ = emit.report_write_state(baseline, reports_root, args.version, args.build)
        if finalized:
            # 历史定稿缺标记：不重写报告（emit-report 会拒绝，或需 --force-amend 留痕），baseline 也不动
            print(json.dumps({"ok": True, "build": args.build, "frozen_in_report": False,
                              "legacy_unmarked": True,
                              "note": "历史定稿报告缺冻结标记，未重写报告、未改 baseline（保留历史）"},
                             ensure_ascii=False))
            return 0
        stamp = args.finalized_at or datetime.datetime.now(datetime.timezone.utc).astimezone().isoformat(timespec="seconds")
        fact = {"build": args.build, "finalized": True, "finalized_at": stamp,
                "outcome": args.outcome, "pass_rate": pass_rate}
        with tempfile.TemporaryDirectory(prefix="aidp-finalize-") as td:
            draft = os.path.join(td, "frozen.json")
            with open(draft, "w", encoding="utf-8") as handle:
                json.dump({"frozen": fact}, handle, ensure_ascii=False)
            # 首次定稿：报告未冻结，emit-report 的正式写入路径落盘（同 build 的普通 --patch 增量回填）
            cp = subprocess.run([sys.executable, os.path.join(HERE, "emit-report.py"), "--repo-root", args.repo_root,
                                 "--reports-root", args.reports_root, "--baseline", baseline,
                                 "--kind", args.kind, "--version", args.version, "--build", args.build,
                                 "--data", draft, "--patch", "--json"], capture_output=True, text=True)
        if cp.returncode != 0:
            print(f"✗ 冻结事实写入报告失败（baseline 未改动，可重跑）：{cp.stdout[-400:]}{cp.stderr[-400:]}", file=sys.stderr)
            return 4

    # 读回校验：冻结事实必须确实随报告保存
    back = emit.report_frozen_fact(reports_root, args.version, args.build)
    if not back or back.get("build") != args.build or back.get("finalized") is not True:
        print("✗ 读回校验失败：报告内未见冻结事实，baseline 不置冻结", file=sys.stderr)
        return 5
    stamp = back.get("finalized_at") or "@now"
    outcome = back.get("outcome", args.outcome)
    try:
        if outcome not in OUTCOMES:
            raise ValueError("冻结记录的 outcome 非法")
        pass_rate = parse_pass_rate(json.dumps(back.get("pass_rate", pass_rate)))
    except ValueError as exc:
        print(f"✗ 冻结记录非法，baseline 未改动：{exc}", file=sys.stderr)
        return 5
    state_fields = ["status", "closed"] if outcome == "closed" else []
    bl = subprocess.run([sys.executable, os.path.join(HERE, "baseline_edit.py"), "--baseline", os.path.abspath(baseline),
                         "--version", args.version, "--build", args.build,
                         "set", *state_fields, "ai_report_finalized", "true",
                         "ai_report_finalized_at", stamp, "finished_at", stamp,
                         "pass_rate", json.dumps(pass_rate)],
                        capture_output=True, text=True, cwd=args.repo_root)
    if bl.returncode != 0:
        print(f"✗ baseline 冻结标记写入失败（报告已冻结，重跑本脚本可续完）：{bl.stderr[-300:]}", file=sys.stderr)
        return 6
    print(json.dumps({"ok": True, "build": args.build, "outcome": outcome, "frozen_in_report": True,
                      "pass_rate": pass_rate, "finalized_at": back.get("finalized_at")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
