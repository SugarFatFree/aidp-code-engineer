#!/usr/bin/env python3
"""从 stdin（或 --file）的 JSON 取一个字段并打印；替代命令/流程里手写的 python3 -c 'json.load(...)'。

用法：
  ... | aidp_json.py get execution_context          # 缺字段 → 退出码 2 + 说明（不静默打印 None）
  ... | aidp_json.py get prev_released_tag --default ''   # 缺字段或 null → 打印默认值
  ... | aidp_json.py get authorized_actions --contains live-tests   # 打印 1/0
  ... | aidp_json.py get unsettled_handoffs --len --default 0       # 列表长度
  ... | aidp_json.py get unfreeze --flag                  # 值恰为 true 打印 1，否则 0（缺字段也是 0）
  ... | aidp_json.py get unfreezable --join ' '           # 列表按分隔符拼接
  ... | aidp_json.py get target_only --lower              # 小写文本（true/false）
  ... | aidp_json.py get converged --as-int --file F      # 布尔/整数转 1/0；缺字段或类型不符 → 退出码 2（不当作 0）
  aidp_json.py get run_ids --file run.jsonl --last-line --join ' '   # JSONL 取最后一个非空行再取字段

路径：用 . 分隔的键，纯数字段按列表下标（如 slot.slot_id、open.0）；键名本身含 . 的不支持。
退出码：0 成功；2 输入问题（JSON 非法 / 字段缺失且无 --default / 类型不符）。
"""
import argparse
import json
import sys

MISSING = object()


def lookup(data, path):
    """取路径值；任一段不存在返回 MISSING，路径穿过非容器同样视为缺失。"""
    cursor = data
    for part in path.split("."):
        if isinstance(cursor, dict) and part in cursor:
            cursor = cursor[part]
        elif isinstance(cursor, list) and part.isdigit() and int(part) < len(cursor):
            cursor = cursor[int(part)]
        else:
            return MISSING
    return cursor


def render(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def fail(message):
    print(f"aidp_json: {message}", file=sys.stderr)
    return 2


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    get = sub.add_parser("get", help="取一个字段")
    get.add_argument("path")
    get.add_argument("--file", help="从文件读 JSON；缺省读 stdin")
    get.add_argument("--last-line", action="store_true", help="输入是 JSONL：只取最后一个非空行")
    get.add_argument("--default", help="字段缺失或为 null 时打印的值")
    shape = get.add_mutually_exclusive_group()
    shape.add_argument("--contains", metavar="VALUE", help="列表/字符串含该值打印 1，否则 0")
    shape.add_argument("--len", action="store_true", help="打印列表/字符串/对象长度")
    shape.add_argument("--flag", action="store_true", help="值恰为 true 打印 1，否则 0")
    shape.add_argument("--join", metavar="SEP", help="列表按 SEP 拼接")
    shape.add_argument("--lower", action="store_true", help="文本转小写")
    shape.add_argument("--as-int", action="store_true", help="布尔/整数转 1/0 打印；缺字段或类型不符退出码 2")
    args = parser.parse_args(argv)

    try:
        text = open(args.file, encoding="utf-8").read() if args.file else sys.stdin.read()
        if args.last_line:
            lines = [line for line in text.splitlines() if line.strip()]
            if not lines:
                return fail("JSONL 输入为空")
            text = lines[-1]
        data = json.loads(text)
    except (OSError, ValueError) as exc:
        return fail(f"读不到合法 JSON：{exc}")

    value = lookup(data, args.path)
    if args.as_int:
        if isinstance(value, (bool, int)):
            print(int(value))
            return 0
        return fail(f"字段 {args.path} " + ("缺失" if value is MISSING else "不是布尔/整数"))
    if args.flag:
        print(1 if value is True else 0)
        return 0
    if value is MISSING or value is None:
        if args.default is None:
            return fail(f"字段 {args.path} 缺失" + ("" if value is MISSING else "（为 null）"))
        value = args.default
        if args.len or args.contains is not None or args.join is not None:
            # 默认值参与形态运算时按文本/数字处理：--len --default 0 直接输出 0。
            print(value)
            return 0
    if args.contains is not None:
        if not isinstance(value, (list, str)):
            return fail(f"字段 {args.path} 不是列表或字符串，无法判断包含")
        print(1 if args.contains in value else 0)
    elif args.len:
        if not isinstance(value, (list, str, dict)):
            return fail(f"字段 {args.path} 没有长度")
        print(len(value))
    elif args.join is not None:
        if not isinstance(value, list):
            return fail(f"字段 {args.path} 不是列表，无法拼接")
        print(args.join.join(render(item) for item in value))
    else:
        text = render(value)
        print(text.lower() if args.lower else text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
