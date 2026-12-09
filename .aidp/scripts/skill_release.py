#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""skill_release.py — 项目自研 Agent 技能的可选版本化打包 / 裁剪器。

## 它解决什么

项目自研、要交付给下游 / 终端 Agent 的技能，常见坏做法是「每出一版复制一份目录」：
仓库膨胀、改一处要找 N 处、diff 噪音、目录名说 1.0.13 而元数据写别的版本、仓库里还没有
发布产物。本脚本把「一份可编辑源 + N 个不可编辑发布快照」做成确定性动作：

    code/skills/<skill-id>/        ← 唯一可编辑源（目录名 = 技能标识，不带版本）
    code/skills/release/<id>-<x.y.z>.zip   ← 发布产物，每个技能保留最近 N 个

规则单一信源见 `{{AIDP_HOME}}/reference/项目自研技能约定.md`。

## 全程可选、按需

- `code/skills/` 不存在、或其中没有任何含 `SKILL.md` 的技能目录 → **不适用**，
  输出 `{"applicable": false}` 并 `exit 0`，**绝不创建目录**。
- 发布目录 `release/` 只在**真正写出一个包**时才创建；`--dry-run` 全程不写盘。
- 本脚本**不会自动运行**：由人 / CI 在需要交付时显式调用；是否接自动钩子由项目自定。

## 判据（确定性，零语义推断）

- 版本唯一来源 = 技能 `SKILL.md` frontmatter 的 `version:` 字段（不依赖 pyyaml）。
  `manifest.json` 若存在且 `version` 与之一致则忽略，不一致即报错（防双写漂移）。
- 目录名必须等于 frontmatter 的 `name`（防「包名说 A、内容其实是 B」）。
- 包内 `SKILL.md` 必须在**根**，且不得让所有条目共用一个顶层目录前缀
  （消费端按包根查找 SKILL.md，多包一层是兼容逻辑而非契约）。
- 排除测试与缓存：`tests/`、`__pycache__/`、`*.pyc`、`.DS_Store`、`Thumbs.db`
  以及凭据文件 `config.json` / `.env` / `auth.*.json`。

用法：

    python3 {{AIDP_HOME}}/scripts/skill_release.py --skill my-skill
    python3 {{AIDP_HOME}}/scripts/skill_release.py --all --keep 5 --dry-run --json
    python3 {{AIDP_HOME}}/scripts/skill_release.py --self-check

退出码：0 = 成功 / 不适用；1 = 校验或打包失败；2 = 入参错。
"""
from __future__ import annotations

import sys as _aidp_sys
from pathlib import Path as _AidpPath

_aidp_scripts = str(_AidpPath(__file__).resolve().parent)
if _aidp_scripts not in _aidp_sys.path:
    _aidp_sys.path.insert(0, _aidp_scripts)
from aidp_runtime import project_root  # noqa: E402

import argparse
import json
import os
import re
import sys
import tempfile
import zipfile
from pathlib import Path

SKILLS_REL = ("code", "skills")
RELEASE_DIRNAME = "release"
DEFAULT_KEEP = 3

# 打包排除（与 scaffold_lib.is_ignored 同口径，但脚本要下发，不能 import 脚手架模块）
EXCLUDE_DIR_PARTS = {"__pycache__", "tests", ".git", ".pytest_cache", ".mypy_cache"}
EXCLUDE_SUFFIXES = {".pyc", ".pyo"}
EXCLUDE_FILES = {".DS_Store", "Thumbs.db", "config.json"}
# `.env` 及其变体（.env.local / .env.production …）都是凭据载体，一律不进包（与根 .gitignore 同口径）
_ENV_RE = re.compile(r"^\.env(\..*)?$")
# `auth.json` / `auth.token.json` 等 auth 开头的 json 凭据（裸 auth.json 也必须排除）
_CRED_RE = re.compile(r"^auth(\..+)?\.json$")
_SEMVER_RE = re.compile(r"^[Vv]?(\d+)\.(\d+)\.(\d+)$")


class PackagingError(RuntimeError):
    """技能元数据不合法或打包自检不通过。"""


def _skills_root(root: Path) -> Path:
    return Path(root).joinpath(*SKILLS_REL)


def _release_root(root: Path) -> Path:
    return _skills_root(root) / RELEASE_DIRNAME


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def _frontmatter_block(text: str):
    """→ frontmatter 正文（不含首尾 `---`）；不是合法块则 None。"""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            return "\n".join(lines[1:i])
    return None


def _frontmatter_fields(block: str) -> dict:
    """只取顶层 `key: value`（跳过缩进续行、注释、无冒号行）。"""
    out = {}
    for line in block.splitlines():
        if not line or line[:1] in (" ", "\t", "#"):
            continue
        if ":" not in line:
            continue
        key, _, val = line.partition(":")
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
            val = val[1:-1]
        out.setdefault(key, val)
    return out


def _skill_meta(skill_dir: Path):
    """→ (name, version)；校验失败抛 PackagingError。"""
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        raise PackagingError("缺 SKILL.md")
    block = _frontmatter_block(_read(skill_md))
    if block is None:
        raise PackagingError("SKILL.md 缺完整 frontmatter（首行 `---` … 闭合 `---`）")
    fields = _frontmatter_fields(block)
    name = fields.get("name", "").strip()
    if not name:
        raise PackagingError("frontmatter 缺 name")
    if name != skill_dir.name:
        raise PackagingError(f"frontmatter name「{name}」与目录名「{skill_dir.name}」不一致")
    version = fields.get("version", "").strip()
    if not version:
        raise PackagingError("frontmatter 缺 version（版本唯一来源，必须在 SKILL.md 声明）")
    m = _SEMVER_RE.match(version)
    if not m:
        raise PackagingError(f"version「{version}」不是语义版本 x.y.z")
    version = "%s.%s.%s" % m.groups()
    _check_manifest_version(skill_dir, version)
    return name, version


def _check_manifest_version(skill_dir: Path, version: str):
    """manifest.json 若声明 version，必须与 SKILL.md 一致；无法解析为 x.y.z 也算漂移（不静默放行）。"""
    manifest = skill_dir / "manifest.json"
    if not manifest.is_file():
        return
    try:
        data = json.loads(_read(manifest))
    except (OSError, ValueError):
        raise PackagingError("manifest.json 不是合法 JSON")
    mv = str(data.get("version", "")).strip() if isinstance(data, dict) else ""
    if not mv:
        return
    mm = _SEMVER_RE.match(mv)
    if mm is None or ("%s.%s.%s" % mm.groups()) != version:
        raise PackagingError(
            f"版本双写漂移：SKILL.md={version} 但 manifest.json={mv}（只保留 SKILL.md 一处）")


def _excluded(rel_parts) -> bool:
    parts = list(rel_parts)
    if any(p in EXCLUDE_DIR_PARTS for p in parts):
        return True
    name = parts[-1] if parts else ""
    return (name in EXCLUDE_FILES or Path(name).suffix in EXCLUDE_SUFFIXES
            or bool(_ENV_RE.match(name)) or bool(_CRED_RE.match(name)))


def _iter_skill_files(skill_dir: Path):
    """→ [(arcname, Path)]，arcname 相对技能目录（SKILL.md 落在包根）。"""
    out = []
    for p in sorted(skill_dir.rglob("*")):
        if not p.is_file() or p.is_symlink():
            continue
        rel = p.relative_to(skill_dir)
        if _excluded(rel.parts):
            continue
        out.append((rel.as_posix(), p))
    return out


def _zip_structure_problems(names) -> list:
    problems = []
    files = [n for n in names if not n.endswith("/")]
    if "SKILL.md" not in files:
        problems.append("包根缺 SKILL.md（消费端按包根查找）")
    if files and all("/" in n for n in files):
        tops = {n.split("/", 1)[0] for n in files}
        if len(tops) == 1:
            problems.append("所有条目共用一个顶层前缀 %s/（应把技能内容直接放在包根）"
                            % next(iter(tops)))
    return problems


def _verify_zip(path: Path) -> list:
    with zipfile.ZipFile(path) as z:
        if z.testzip() is not None:
            return ["压缩包完整性校验失败（CRC 不匹配）"]
        names = z.namelist()
    if not names:
        return ["压缩包为空"]
    return _zip_structure_problems(names)


def _build(skill_dir: Path, version: str, release_root: Path, dry_run: bool):
    """→ 目标 zip 路径（dry-run 不写盘）。校验失败抛 PackagingError。"""
    dst = release_root / ("%s-%s.zip" % (skill_dir.name, version))
    if dry_run:
        return dst
    files = _iter_skill_files(skill_dir)
    if not files:
        raise PackagingError("技能目录无任何可打包文件")
    created_parent = not release_root.exists()
    release_root.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".tmp")
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            for arc, p in files:
                z.write(p, arc)
        problems = _verify_zip(tmp)
        if problems:
            raise PackagingError("；".join(problems))
        os.replace(tmp, dst)
    except BaseException:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        # 「release/ 只在真写出一个包时才出现」：构建失败且该目录是本次新建的空目录 → 回收
        if created_parent:
            try:
                release_root.rmdir()
            except OSError:
                pass
        raise
    return dst


def _existing_zips(release_root: Path, name: str):
    """→ [(版本键, Path)]：只认 `<name>-x.y.z.zip`。"""
    out = []
    if not release_root.is_dir():
        return out
    for p in release_root.iterdir():
        if not p.is_file():
            continue
        m = re.match(r"^%s-(\d+)\.(\d+)\.(\d+)\.zip$" % re.escape(name), p.name)
        if m:
            out.append((tuple(int(g) for g in m.groups()), p))
    return out


def _prune(release_root: Path, name: str, keep: int, current: Path, dry_run: bool) -> list:
    """按语义版本倒序保留 keep 个历史包，其余删除（dry-run 只报告）。

    ⛔ `current`（本次刚打出的包）**永不进入淘汰集合**：回滚发布时（新版本号低于已存在的包）
    若把它一并按 keep 裁剪，会「刚写出就删掉」而 JSON 仍报 built 成功、exit 0 —— 产物静默丢失。
    故保留集 = {current} + 历史包中版本最高的 keep-1 个；被淘汰的只有历史包。
    """
    cands = [kv for kv in _existing_zips(release_root, name) if kv[1].name != current.name]
    cands.sort(key=lambda kv: kv[0], reverse=True)
    # 本次包占一个名额；历史包再保留 max(keep-1, 0) 个
    history_keep = max(keep - 1, 0)
    pruned = []
    for _key, path in cands[history_keep:]:
        pruned.append(path.name)
        if not dry_run:
            try:
                path.unlink()
            except FileNotFoundError:
                pass
    return pruned


def _discover_skills(root: Path) -> list:
    base = _skills_root(root)
    if not base.is_dir():
        return []
    return sorted(p for p in base.iterdir()
                  if p.is_dir() and p.name != RELEASE_DIRNAME and (p / "SKILL.md").is_file())


def run(root, skill=None, all_=False, keep=DEFAULT_KEEP, dry_run=False) -> dict:
    root = Path(root)
    result = {"applicable": True, "dry_run": dry_run, "keep": keep,
              "results": [], "errors": []}
    discovered = _discover_skills(root)
    if skill is None and not all_:
        if not discovered:
            result.update({"applicable": False, "reason": "no-seldom-skills"})
            return result
        all_ = True                       # 仅一个技能 / 未指定时按全部处理更直观
    if skill is not None:
        targets = [_skills_root(root) / skill]
    else:
        targets = discovered
        if not targets:
            result.update({"applicable": False, "reason": "no-seldom-skills"})
            return result

    release_root = _release_root(root)
    for skill_dir in targets:
        item = {"skill": skill_dir.name, "built": None, "pruned": [], "version": None}
        try:
            if not skill_dir.is_dir():
                raise PackagingError("技能目录不存在")
            name, version = _skill_meta(skill_dir)
            item["version"] = version
            dst = _build(skill_dir, version, release_root, dry_run)
            item["built"] = dst.relative_to(root).as_posix()
            item["pruned"] = _prune(release_root, name, keep, dst, dry_run)
        except PackagingError as exc:
            item["error"] = str(exc)
            result["errors"].append({"skill": skill_dir.name, "reason": str(exc)})
        result["results"].append(item)
    return result


def _print_human(res: dict):
    if not res["applicable"]:
        print("ℹ️ 不适用：%s 下没有含 SKILL.md 的自研技能（未创建任何目录）"
              % "/".join(SKILLS_REL))
        return
    tag = "（dry-run，未写盘）" if res["dry_run"] else ""
    for item in res["results"]:
        if item.get("error"):
            print("❌ %s：%s" % (item["skill"], item["error"]))
            continue
        print("✅ %s@%s%s → %s" % (item["skill"], item["version"], tag, item["built"]))
        for name in item["pruned"]:
            print("   🗑️ 裁剪旧包 %s" % name)


def self_check() -> dict:
    checks = {}
    with tempfile.TemporaryDirectory(prefix="aidp-skill-release-") as td:
        root = Path(td)
        base = _skills_root(root)
        base.mkdir(parents=True)

        # 阴性：空技能根 → applicable false，且不建 release/
        res = run(root, all_=True)
        checks["空技能根不适用且不建目录"] = (
            res["applicable"] is False and not _release_root(root).exists())

        # 正常打包
        sk = base / "demo"
        sk.mkdir()
        (sk / "SKILL.md").write_text("---\nname: demo\nversion: 1.0.0\n---\n# demo\n",
                                     encoding="utf-8")
        (sk / "scripts").mkdir()
        (sk / "scripts" / "a.py").write_text("print(1)\n", encoding="utf-8")
        (sk / "__pycache__").mkdir()
        (sk / "__pycache__" / "a.pyc").write_bytes(b"\x00")
        (sk / "config.json").write_text("{}\n", encoding="utf-8")
        (sk / ".env.local").write_text("SECRET=1\n", encoding="utf-8")
        (sk / "auth.json").write_text("{}\n", encoding="utf-8")
        (sk / "tests").mkdir()
        (sk / "tests" / "t.py").write_text("x\n", encoding="utf-8")
        res = run(root, skill="demo")
        item = res["results"][0]
        zpath = root / item["built"] if item["built"] else None
        checks["打包成功"] = bool(zpath and zpath.is_file())
        if zpath and zpath.is_file():
            with zipfile.ZipFile(zpath) as z:
                names = z.namelist()
            checks["包根有 SKILL.md"] = "SKILL.md" in names
            checks["无顶层前缀"] = all(not n.startswith("demo/") for n in names)
            checks["排除缓存/凭据/测试"] = (
                not any("__pycache__" in n or n.endswith(".pyc") or n == "config.json"
                        or n == ".env.local" or n == "auth.json"
                        or n.startswith("tests/") for n in names))

        # 回滚发布：current 永不被裁掉
        roll = base / "roll"
        roll.mkdir()
        (roll / "SKILL.md").write_text("---\nname: roll\nversion: 1.0.0\n---\n", encoding="utf-8")
        (release_root := _release_root(root)).mkdir(parents=True, exist_ok=True)
        (release_root / "roll-2.0.0.zip").write_bytes(b"old")
        rres = run(root, skill="roll", keep=1)
        kept = {p.name for p in _release_root(root).glob("roll-*.zip")}
        checks["回滚不删本次包"] = "roll-1.0.0.zip" in kept and rres["results"][0]["built"]
        checks["回滚裁掉更旧历史包"] = "roll-2.0.0.zip" not in kept

        # 阳性对照：构造多套一层 → 结构自检必须报红
        wrapped = ["demo/SKILL.md", "demo/scripts/a.py"]
        checks["阳性对照-多套一层报红"] = bool(_zip_structure_problems(wrapped))

        # 缺 version
        bad = base / "bad"
        bad.mkdir()
        (bad / "SKILL.md").write_text("---\nname: bad\n---\n", encoding="utf-8")
        res = run(root, skill="bad")
        checks["缺version报错"] = bool(res["errors"])

        # 名字不符
        mism = base / "mism"
        mism.mkdir()
        (mism / "SKILL.md").write_text("---\nname: other\nversion: 1.0.0\n---\n",
                                       encoding="utf-8")
        checks["目录名与name不符报错"] = bool(run(root, skill="mism")["errors"])

    return {"passed": all(checks.values()), "checks": checks}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="项目自研技能的可选版本化打包 / 裁剪（code/skills/）")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--all", action="store_true", help="打包 code/skills/ 下全部技能")
    g.add_argument("--skill", metavar="ID", help="只处理指定技能目录")
    ap.add_argument("--keep", type=int, default=DEFAULT_KEEP,
                    help="每个技能保留最近几个发布包（默认 3）")
    ap.add_argument("--dry-run", action="store_true", help="只报告，不写盘、不删包")
    ap.add_argument("--json", action="store_true", help="机读 JSON 输出")
    ap.add_argument("--root", default=None, help="项目根（默认由脚本位置解析）")
    ap.add_argument("--self-check", action="store_true", help="阳性/阴性对照自检")
    a = ap.parse_args(argv)

    if a.self_check:
        res = self_check()
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["passed"] else 1
    if a.keep < 1:
        sys.stderr.write("✗ --keep 至少为 1\n")
        return 2

    root = Path(a.root) if a.root else project_root(__file__)
    res = run(root, skill=a.skill, all_=a.all, keep=a.keep, dry_run=a.dry_run)
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        _print_human(res)
    return 1 if res["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
