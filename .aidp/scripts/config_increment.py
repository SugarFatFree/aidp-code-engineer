#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""config_increment.py — 配置增量的确定性工具（约定 37.5）：两版全量 → 键级 diff → 增量文件 / 清单草稿。

## 为什么需要

增量轨回答「已有环境怎么升级」。全量轨每个有变化的配置文件（Nacos yml、nginx.conf …），
增量轨 `配置文件/增量/` 必须有**同名**文件，只含本版新增或取值变化的节点——
靠人凭印象写，必然漏键 / 多键（下游反馈：只有清单、没有可直接合并的增量文件；清单与实际差异对不上）。
所以增量内容一律由「上一版全量 vs 本版全量」的**键级 diff 机械生成**，每一项都能在 diff 里找到出处。

## 子命令

    config_increment.py diff     --version V0.2.0 [--root R]        # 键级 diff（JSON）
    config_increment.py generate --version V0.2.0 [--root R] [--write] [--force] [--manifest-out FILE]

* `diff`：对每个有差异的全量配置文件输出 `added` / `changed` / `removed`（键路径 → 值）。
* `generate`：键值型（yml / yaml / properties）按 diff 生成增量文件——**只含新增 + 取值变化的键**，沿用全量文件里
  这些键的原注释与缩进；删除项写进文末注释；同时输出 `配置项清单.md` 草稿（只做索引与变更摘要，不贴 yml 内容）。
  默认只打印计划（干运行）；`--write` 才落盘，已存在的增量文件不覆盖（`--force` 才覆盖）。
* 指令型（nginx / compose / k8s 等运行时部署文件）与其它非键值文件：**不自动生成**，只提示「有差异，需人工写改动块」
  ——必须由人写「改动的 location/server/service 块 + 插入位置 + 生效动作」，且显式标注「片段，禁止整文件覆盖现网」。

首个版本（`docs/deployment` 下无更早版本）没有增量轨，两个子命令都直接报告「首版，无需增量」。

退出码：0 = 成功；2 = 入参 / 路径错误。
"""
import sys as _aidp_sys
from pathlib import Path as _AidpPath
_aidp_scripts = str(_AidpPath(__file__).resolve().parent)
if _aidp_scripts not in _aidp_sys.path:
    _aidp_sys.path.insert(0, _aidp_scripts)
import argparse
import json
import re
import sys
from pathlib import Path

# 运行时部署文件（nginx / compose / k8s / 任意 .conf）：指令型，不是「键值」。与 release_baseline_check 同一信源。
RUNTIME_DEPLOY_RE = re.compile(r"^(nginx.*\.conf|.*\.conf|docker-compose.*\.ya?ml|k8s-.*\.ya?ml)$", re.I)
KV_SUFFIXES = (".yml", ".yaml", ".properties")

ADDRESS_WORDS = frozenset((
    "url", "urls", "uri", "uris", "endpoint", "endpoints", "address", "addr", "host", "hostname", "domain", "origin"))
URL_VALUE_RE = re.compile(r"^(?:[a-z][a-z0-9+.\-]*://|jdbc:[a-z0-9]+:)", re.I)
ENV_DEFAULT_RE = re.compile(r"^\$\{[^:}]*:([^}]*)\}$")
NET_MARK_RE = re.compile(r"内网|外网")
HEADER_SENTENCE = "研发、测试可同值，生产内外网独立、互不可达，必须分别填写"
HEADER_KEY = "生产内外网独立"          # 检查按它判（去空白后包含）
FRAGMENT_MARK = "禁止整文件覆盖现网"


# ── 版本目录 ─────────────────────────────────────────────────────────────

def version_key(name):
    """目录名 → 可比较的数字段元组（V0.1 与 V0.1.0 同版本）；不是版本形态返回 None。"""
    from release_scope import parse_version
    parsed = parse_version(name)
    if parsed is None:
        return None
    nums = list(parsed[0])
    while len(nums) > 1 and nums[-1] == 0:
        nums.pop()
    return tuple(nums)


def previous_version_dir(ver_dir):
    """`docs/deployment` 下紧邻本版的更早版本目录；没有更早版本（首版）返回 None。`归档` / `tools` 不计。"""
    ver_dir = Path(ver_dir)
    mine = version_key(ver_dir.name)
    if mine is None or not ver_dir.parent.is_dir():
        return None
    best = None
    for sib in ver_dir.parent.iterdir():
        if sib == ver_dir or not sib.is_dir() or sib.name in ("tools", "归档"):
            continue
        other = version_key(sib.name)
        if other is not None and other < mine and (best is None or other > best[0]):
            best = (other, sib)
    return best[1] if best else None


# ── 文件分类与轻量解析 ──────────────────────────────────────────────────

def file_kind(rel):
    """'kv' = 键值型（yml / yaml / properties，且不是 compose / k8s）；'manual' = 指令型 / 其它，需人工写块。"""
    name = Path(rel).name
    if RUNTIME_DEPLOY_RE.match(name):
        return "manual"
    return "kv" if name.lower().endswith(KV_SUFFIXES) else "manual"


def full_config_files(full_dir):
    """全量轨下的非 Markdown、非隐藏文件 → {相对路径(posix): Path}。"""
    out = {}
    full_dir = Path(full_dir)
    if not full_dir.is_dir():
        return out
    for p in sorted(full_dir.rglob("*")):
        if not p.is_file() or p.suffix.lower() == ".md" or any(part.startswith(".") for part in p.relative_to(full_dir).parts):
            continue
        out[p.relative_to(full_dir).as_posix()] = p
    return out


def split_comment(raw):
    """拆行内注释（`#` 在行首或前为空白，引号内不算）→ (代码部分, 注释文本或 None)。"""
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


def _norm_value(raw):
    v = (raw or "").strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
        v = v[1:-1]
    return v


_KEY_LINE_RE = re.compile(r"^([^:#\s\-][^:#]*?|-[^:#\s][^:#]*?)\s*:(?:\s+(.*))?$")


def scan_kv(text, name="x.yml"):
    """键值文件 → (lines, entries)。entry = {path, parent, indent, start, end, value, leaf, comment_above, inline}。

    yml：嵌套键 → 点路径；`- x` 列表项与块标量（`|` `>`）并入所属键的值（整体比较）；列表项里的映射不展开。
    properties：`a.b=v` / `a.b: v` 平铺，行尾 `\\` 续行并入。注释行 `#` / `!` 不产生键。
    只做「键级 diff 与文本截取」够用的解析，不求完整 YAML 语义——解析不了的行跳过（宁漏勿错）。
    """
    lines = text.splitlines()
    props = name.lower().endswith(".properties")
    entries = []
    stack = []                  # [(indent, entry)]
    in_block = None             # 块标量所属键 entry + 缩进
    in_list = None              # (list 缩进, 所属 entry)
    i = 0
    while i < len(lines):
        raw = lines[i]
        s = raw.strip()
        indent = len(raw) - len(raw.lstrip(" "))
        if not s:
            i += 1
            continue
        if in_block is not None:
            ent, bind = in_block
            if indent > bind:
                ent["value"] += ("\n" if ent["value"] else "") + s
                ent["end"] = i
                i += 1
                continue
            in_block = None
        if s.startswith("#") or (props and s.startswith("!")):
            i += 1
            continue
        if props:
            m = re.match(r"^([^=:\s#!][^=:]*?)\s*[=:]\s*(.*)$", s)
            if not m:
                i += 1
                continue
            start, val = i, m.group(2)
            while val.endswith("\\") and i + 1 < len(lines):
                i += 1
                val = val[:-1] + lines[i].strip()
            entries.append({"path": m.group(1).strip(), "parent": None, "indent": 0, "start": start, "end": i,
                            "value": _norm_value(split_comment(val)[0]), "leaf": True})
            i += 1
            continue
        if in_list is not None:
            lind, ent = in_list
            if s.startswith("- ") or s == "-" or indent > lind:
                ent["value"] += ("\n" if ent["value"] else "") + split_comment(s)[0].strip()
                ent["end"] = i
                i += 1
                continue
            in_list = None
        if s.startswith("- ") or s == "-":
            # 无归属的列表项（上一个键行已被 pop）：挂到最近的空值键
            cand = next((e for ind, e in reversed(stack) if ind <= indent and not e["value"]), None)
            if cand is not None:
                cand["value"] += split_comment(s)[0].strip()
                cand["end"] = i
                in_list = (indent, cand)
            i += 1
            continue
        m = _KEY_LINE_RE.match(split_comment(s)[0].strip())
        if not m:
            i += 1
            continue
        key = m.group(1).strip().strip("'\"")
        val = _norm_value(m.group(2))
        while stack and stack[-1][0] >= indent:
            stack.pop()
        parent = stack[-1][1] if stack else None
        if parent is not None:
            parent["leaf"] = False
        ent = {"path": (parent["path"] + "." if parent else "") + key, "parent": parent, "indent": indent,
               "start": i, "end": i, "value": val, "leaf": True}
        entries.append(ent)
        stack.append((indent, ent))
        if val in ("|", ">", "|-", ">-", "|+", ">+"):
            ent["value"] = ""
            in_block = (ent, indent)
        i += 1
    # 注释：行内 + 紧邻上方的连续注释块
    for ent in entries:
        raw = lines[ent["start"]]
        ent["inline"] = (split_comment(raw)[1] or "").strip()
        above = []
        j = ent["start"] - 1
        while j >= 0 and lines[j].strip().startswith(("#", "!") if props else ("#",)):
            above.append(lines[j].strip().lstrip("#!").strip())
            j -= 1
        ent["above_start"] = j + 1
        ent["comment_above"] = list(reversed(above))
    return lines, entries


def leaf_map(text, name="x.yml"):
    """文本 → {完整键路径: 值}，只收叶子键。"""
    _, entries = scan_kv(text, name)
    out = {}
    for e in entries:
        if e["leaf"]:
            out[e["path"]] = e["value"]
    return out


def _norm_text(text):
    """指令型文件比对：去注释行 / 空行 / 行尾空白。"""
    return "\n".join(l.rstrip() for l in text.splitlines() if l.strip() and not l.strip().startswith("#"))


def diff_maps(old, new):
    added = {k: v for k, v in new.items() if k not in old}
    changed = {k: {"old": old[k], "new": v} for k, v in new.items() if k in old and old[k] != v}
    removed = {k: v for k, v in old.items() if k not in new}
    return {"added": added, "changed": changed, "removed": removed}


def plan(prev_dir, ver_dir):
    """上一版全量 vs 本版全量 → [{file, kind, status, added, changed, removed}]，status ∈ added/changed/removed/same。

    键值型按键级 diff 判（只改注释 / 空白 = same）；指令型按「去注释去空白」文本判。
    """
    old = full_config_files(Path(prev_dir) / "配置文件" / "全量")
    new = full_config_files(Path(ver_dir) / "配置文件" / "全量")
    out = []
    for rel in sorted(set(old) | set(new)):
        kind = file_kind(rel)
        item = {"file": rel, "kind": kind, "added": {}, "changed": {}, "removed": {}}
        old_text = old[rel].read_text(encoding="utf-8", errors="replace") if rel in old else None
        new_text = new[rel].read_text(encoding="utf-8", errors="replace") if rel in new else None
        if new_text is None:
            item["status"] = "removed"
            if kind == "kv":
                item["removed"] = leaf_map(old_text, rel)
        elif old_text is None:
            item["status"] = "added"
            if kind == "kv":
                item["added"] = leaf_map(new_text, rel)
        elif kind == "kv":
            d = diff_maps(leaf_map(old_text, rel), leaf_map(new_text, rel))
            item.update(d)
            item["status"] = "changed" if (d["added"] or d["changed"] or d["removed"]) else "same"
        else:
            item["status"] = "same" if _norm_text(old_text) == _norm_text(new_text) else "changed"
        out.append(item)
    return out


def needs_increment_file(item):
    """该全量文件在增量轨需要同名文件吗：本版新增 / 有变化，且不是「整个文件被删」。键值型只删键也要（删除项在文末注释）。"""
    return item["status"] in ("added", "changed")


# ── 增量文件 / 清单渲染 ──────────────────────────────────────────────────

def is_address_entry(ent):
    """地址类配置项（URL / 地址 / 端点）：值是 URL 形态，或键名末词是 url / uri / endpoint / address / host …。"""
    if not ent["leaf"]:
        return False
    val = ent["value"].strip()
    m = ENV_DEFAULT_RE.match(val)
    if m:
        val = m.group(1).strip()
    elif re.match(r"^\$\{[^}]*\}$", val):
        return False
    if not val or val.lower() in ("true", "false", "null", "~") or val.isdigit():
        return False
    if URL_VALUE_RE.match(val):
        return True
    leaf = ent["path"].rsplit(".", 1)[-1]
    words = [w.lower() for w in re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", leaf).replace("-", " ").replace("_", " ").split()]
    return bool(words) and words[-1] in ADDRESS_WORDS


def render_increment(new_text, name, keys, removed, prev_name, ver_name):
    """按所选叶子键从全量文本截取增量文件：保留原缩进 / 注释，祖先键只带键行；删除项写文末注释。"""
    lines, entries = scan_kv(new_text, name)
    keys = set(keys)
    chosen = [e for e in entries if e["leaf"] and e["path"] in keys]
    keep = set()
    for e in chosen:
        keep.update(range(e["above_start"], e["end"] + 1))
        anc = e["parent"]
        while anc is not None:
            keep.add(anc["start"])
            anc = anc["parent"]
    body, prev = [], None
    for idx in sorted(keep):
        if prev is not None and idx != prev + 1:
            body.append("")
        body.append(lines[idx].rstrip())
        prev = idx
    head = [f"# 增量配置片段（仅含本版新增或取值变化的键，可直接合并进现网；未列出的键保持现网原样）",
            f"# 来源：{prev_name} 全量 → {ver_name} 全量 的键级差异（config_increment.py generate）"]
    if any(is_address_entry(e) for e in chosen):
        head.append(f"# {HEADER_SENTENCE}")
    out = head + [""] + body
    if removed:
        out += ["", "# 删除项（现网需手工移除；整段删与单键删以键路径为准，删前确认无其它系统消费）："]
        out += [f"#   {k}" for k in sorted(removed)]
    return "\n".join(out).rstrip("\n") + "\n"


def render_manifest(items, prev_name, ver_name):
    """清单草稿：只做索引与变更摘要（按文件 + 键路径列项），⛔ 不贴 yml 内容 / 取值。"""
    L = [f"# {ver_name} 配置项清单（增量索引）", "",
         f"> 本清单只做索引与变更摘要：新增 / 取值变化的内容见 `配置文件/增量/` 下**同名增量文件**，此处不重复粘贴。",
         f"> 清单与增量文件均由 {prev_name} → {ver_name} 全量的键级 diff 生成（`config_increment.py generate`），每项可在 diff 找到出处。", ""]
    todo = [i for i in items if i["status"] in ("added", "changed", "removed")]
    L += ["## 增量文件索引", "", "| 配置文件 | 增量文件 | 类型 | 新增 | 取值变化 | 删除 |", "|---|---|---|---|---|---|"]
    for i in todo:
        if i["status"] == "removed":
            L.append(f"| `{i['file']}` | —（整个文件已删除） | {i['kind']} | 0 | 0 | {len(i['removed']) or '整文件'} |")
        elif i["kind"] == "kv":
            L.append(f"| `{i['file']}` | `增量/{i['file']}` | 键值 | {len(i['added'])} | {len(i['changed'])} | {len(i['removed'])} |")
        else:
            L.append(f"| `{i['file']}` | `增量/{i['file']}`（人工编写） | 指令型 | — | — | — |")
    if not todo:
        L.append("| （本版配置无变化） | — | — | 0 | 0 | 0 |")
    for title, field in (("新增", "added"), ("取值变化", "changed"), ("删除", "removed")):
        L += ["", f"## {title}", "", "| 文件 | 配置项 | 说明 |", "|---|---|---|"]
        rows = [(i["file"], k) for i in todo if i["kind"] == "kv" for k in sorted(i[field])]
        if field == "removed":
            rows += [(i["file"], "（整个文件）") for i in todo if i["status"] == "removed"]
        L += [f"| `{f}` | `{k}` | |" for f, k in rows] or ["| 无 | | |"]
    manual = [i for i in todo if i["kind"] == "manual" and i["status"] != "removed"]
    if manual:
        L += ["", "## 需人工编写的增量块（指令型）", "", "| 文件 | 插入位置 | 生效动作 |", "|---|---|---|"]
        L += [f"| `{i['file']}` | | |" for i in manual]
    return "\n".join(L) + "\n"


_SEP_RE = re.compile(r"^\|?\s*:?-{2,}")


def parse_manifest(text):
    """解析清单表格 → {"added": {(文件, 键)}, "changed": {...}, "removed": {...}}。

    按 `## ` 标题归类：含「删除」→ removed；含「取值变化」/「变化」→ changed；含「新增」→ added；其余段忽略。
    """
    out = {"added": set(), "changed": set(), "removed": set()}
    cur = None
    for raw in text.splitlines():
        s = raw.strip()
        if s.startswith("#"):
            title = s.lstrip("#").strip()
            cur = ("removed" if "删除" in title else "changed" if "变化" in title
                   else "added" if "新增" in title else None)
            continue
        if cur is None or not s.startswith("|") or _SEP_RE.match(s):
            continue
        cells = [c.strip().strip("`").strip() for c in s.strip("|").split("|")]
        if len(cells) < 2 or cells[0] in ("文件", "配置文件", "") or cells[1] in ("", "配置项", "无", "—", "-"):
            continue
        if cells[1].startswith("（整"):
            continue
        out[cur].add((cells[0], cells[1]))
    return out


# ── 检查用纯函数（release_baseline_check 调用） ───────────────────────────

def increment_keys(text, name):
    """增量文件里实际写了的叶子键路径集合（注释不算）。"""
    return set(leaf_map(text, name))


def header_comment(text):
    """文件头：开头连续的注释 / 空行 / `---`，去空白后拼成一串。"""
    buf = []
    for raw in text.splitlines():
        s = raw.strip()
        if not s or s == "---":
            continue
        if s.startswith(("#", "!")):
            buf.append(s.lstrip("#!"))
            continue
        break
    return re.sub(r"\s+", "", "".join(buf))


def address_findings(text, name):
    """→ (地址类键总数, [缺内外网标注的键路径])。注释 = 行内 + 紧邻上方连续注释块；只检「是否标注」，不检「标得对不对」。"""
    _, entries = scan_kv(text, name)
    addr = [e for e in entries if is_address_entry(e)]
    missing = [e["path"] for e in addr if not NET_MARK_RE.search(e["inline"] + " " + " ".join(e["comment_above"]))]
    return len(addr), missing


# 配置注释要写「后果」而不只是「动作」（约定 37.4-13，B3）：保守判据，只判两种明显缺后果的写法
AUTO_CREATE_RE = re.compile(r"自动创建|自动建|首次[^，。,.\n]{0,8}(?:创建|建)|不存在时[^，。,.\n]{0,8}(?:创建|建)")
PERMISSION_RE = re.compile(r"权限")
PRE_ACTION_RE = re.compile(r"(?:必须|须|需要?|得)先|提前|预先|事先")
CONSEQUENCE_RE = re.compile(r"否则|不然|失败|报错|无法|不可用|导致|不生效|拒绝|异常|丢失|不存在时|没有权限|无权限|表现")


def consequence_findings(text, name):
    """→ [(键路径, 类别)]：类别 `auto_create`（写了自动创建，却没写所需权限或无权限时的表现）/
    `action_only`（写了「必须先 / 提前 / 预先」之类动作，却没写不做会怎样）。

    注释 = 行内 + 紧邻上方连续注释块。保守：没有这两类措辞的注释一律不报；只检「有没有写后果」，不检写得对不对。
    """
    _, entries = scan_kv(text, name)
    out = []
    for e in entries:
        comment = (e["inline"] + " " + " ".join(e["comment_above"])).strip()
        if not comment:
            continue
        if AUTO_CREATE_RE.search(comment):
            if not (PERMISSION_RE.search(comment) and re.search(r"失败|报错|无法|不可用|导致|拒绝|异常|不生效", comment)):
                out.append((e["path"], "auto_create"))
        elif PRE_ACTION_RE.search(comment) and not CONSEQUENCE_RE.search(comment):
            out.append((e["path"], "action_only"))
    return out


def header_missing(text, name):
    """含地址类键但文件头没有「生产内外网独立」说明 → True。"""
    n, _ = address_findings(text, name)
    return n > 0 and HEADER_KEY not in header_comment(text)


_STRIP_RE = re.compile(r"[\s#|*>`\-_,.;:，。；：、()（）\[\]「」『』\"'！!？?]+")


def _squash(s):
    return _STRIP_RE.sub("", s)


def duplicate_explanations(config_text, config_name, md_texts, min_lines=2, min_chars=30):
    """保守判据：某键上方的**多行**注释（≥2 行、去标点空白后 ≥30 字）被整段搬进了某份 .md（且该 .md 提到这个键）。

    → [(键路径, md 名)]。单行 / 短注释、只引用键名、各写各的解释一律不报——宁可漏报不要误报。
    """
    _, entries = scan_kv(config_text, config_name)
    hits = []
    squashed = {n: _squash(t) for n, t in md_texts.items()}
    for e in entries:
        block = [c for c in e["comment_above"] if c]
        if len(block) < min_lines:
            continue
        sig = _squash("".join(block))
        if len(sig) < min_chars:
            continue
        leaf = e["path"].rsplit(".", 1)[-1]
        for n, sq in squashed.items():
            if sig in sq and leaf in md_texts[n]:
                hits.append((e["path"], n))
    return hits


# ── CLI ─────────────────────────────────────────────────────────────────

def _resolve(args):
    root = Path(args.root).resolve()
    ver_dir = root / "docs" / "deployment" / args.version
    if not ver_dir.is_dir():
        return None, None, None, f"版本目录不存在：docs/deployment/{args.version}"
    return root, ver_dir, previous_version_dir(ver_dir), None


def _cmd_diff(args):
    root, ver_dir, prev, err = _resolve(args)
    if err:
        print(json.dumps({"ok": False, "fatal": err}, ensure_ascii=False), file=sys.stderr)
        return 2
    if prev is None:
        print(json.dumps({"ok": True, "first_version": True, "files": [],
                          "note": "首个版本无更早版本，没有增量轨，无需生成配置增量"}, ensure_ascii=False, indent=2))
        return 0
    items = [i for i in plan(prev, ver_dir) if i["status"] != "same"]
    print(json.dumps({"ok": True, "version": ver_dir.name, "previous": prev.name, "files": items},
                     ensure_ascii=False, indent=2))
    return 0


def _cmd_generate(args):
    root, ver_dir, prev, err = _resolve(args)
    if err:
        print(f"❌ {err}", file=sys.stderr)
        return 2
    if prev is None:
        print(f"ℹ️ {ver_dir.name} 是首个版本（docs/deployment 下无更早版本）：没有增量轨，无需生成配置增量")
        return 0
    items = plan(prev, ver_dir)
    inc_dir = ver_dir / "配置文件" / "增量"
    full = full_config_files(ver_dir / "配置文件" / "全量")
    written, skipped, manual = [], [], []
    for i in items:
        if not needs_increment_file(i):
            continue
        rel = i["file"]
        if i["kind"] == "manual":
            manual.append(rel)
            continue
        keys = set(i["added"]) | set(i["changed"])
        if not keys and not i["removed"]:
            continue
        text = render_increment(full[rel].read_text(encoding="utf-8", errors="replace"), rel, keys, i["removed"],
                                prev.name, ver_dir.name)
        dst = inc_dir / rel
        if dst.exists() and not args.force:
            skipped.append(rel)
            continue
        if args.write:
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(text, encoding="utf-8")
        written.append(rel)
    manifest = render_manifest(items, prev.name, ver_dir.name)
    if args.manifest_out:
        out = Path(args.manifest_out)
        if args.write:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(manifest, encoding="utf-8")
    verb = "已写入" if args.write else "将写入（干运行，加 --write 落盘）"
    print(f"📦 配置增量（{prev.name} → {ver_dir.name}）")
    print(f"  {verb}增量文件 {len(written)} 个：" + (", ".join(written) or "无"))
    if skipped:
        print(f"  已存在、未覆盖（--force 才覆盖）：{', '.join(skipped)}")
    for rel in manual:
        print(f"  ⚠️ {rel} 有差异但是指令型 / 非键值文件，不自动生成：请人工写「改动块 + 插入位置 + 生效动作」，"
              f"文件头与每块注释标注「片段，{FRAGMENT_MARK}」")
    if not args.manifest_out:
        print("\n--- 配置项清单.md 草稿 ---")
        print(manifest)
    elif args.write:
        print(f"  清单草稿已写入 {args.manifest_out}")
    return 0


def _self_check():
    old = "a:\n  # 说明\n  b: 1\n  c: x\nd: 1\n"
    new = "a:\n  # 说明\n  b: 2\n  e: y   # 新\nf:\n  - p\n  - q\n"
    d = diff_maps(leaf_map(old), leaf_map(new))
    ok = [d["changed"].get("a.b") == {"old": "1", "new": "2"},
          "a.e" in d["added"] and "f" in d["added"],
          set(d["removed"]) == {"a.c", "d"}]
    txt = render_increment(new, "x.yml", {"a.b", "a.e"}, {"a.c": "x"}, "V1", "V2")
    ok.append(set(leaf_map(txt)) == {"a.b", "a.e"} and "a.c" in txt)
    for label, passed in zip(("changed", "added", "removed", "render"), ok):
        print(("PASS " if passed else "FAIL ") + label)
    return 0 if all(ok) else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description="配置增量：两版全量键级 diff → 增量文件 / 清单草稿（约定 37.5）")
    ap.add_argument("--self-check", action="store_true", help="内置对照自检")
    sub = ap.add_subparsers(dest="cmd")
    for name in ("diff", "generate"):
        p = sub.add_parser(name)
        p.add_argument("--version", required=True)
        p.add_argument("--root", default=".")
        if name == "generate":
            p.add_argument("--write", action="store_true", help="落盘（缺省干运行）")
            p.add_argument("--force", action="store_true", help="覆盖已存在的增量文件")
            p.add_argument("--manifest-out", default=None, help="清单草稿输出路径（需配合 --write 才写）")
    args = ap.parse_args(argv)
    if args.self_check:
        return _self_check()
    if args.cmd == "diff":
        return _cmd_diff(args)
    if args.cmd == "generate":
        return _cmd_generate(args)
    ap.print_usage(sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
