# sprint-selftest · Step 1 详情〔2/2〕— 调用返回后落盘核验归一 + 补充模式

> 本文件是 `/sprint-selftest` 命令 **Step 1** 的完整详细步骤 **第 2 片（共 2 片）**，接续 `step-1-1.md`，覆盖：调用 dev-manual-testcase 返回后的**落盘核验 + 研发自测方案归一** bash（用例/方案缺失 = 硬阻断 `exit 1`）+ **补充模式**（`--supplement={NN}` 前置归位/子目录化脚本 + 落盘/回写规则）。调用前的准备与参数见 `step-1-1.md`。
>
> ⚠️ **权威性**：进入 Step 1 后，以 `step-1-1.md` + 本片为准逐项执行，不得凭命令主体骨架或记忆略过任一子步骤。
> ⚠️ **维护**：本文件与命令主体同属 template 自有、随脚手架下发；改动后同步 bundle 副本 `assets/aidp/flows/sprint-selftest/step-1-2.md`。理据/根因见同目录 `rationale.md`。

---

**调用返回后必须执行 bash 落盘核验 + 研发自测方案归一**（三件套防御 + 新 SKILL 适配）：

```bash
# Step 1 调用结束后的"落盘核验 + 归一"（索引态：00_索引.md + 01_研发自测方案.md + 用例从 02_ 起）
# 每段 bash 独立执行；仅 Git 索引内的源走 git mv，新产物/无 Git 走普通移动。
selftest_move() {
  if [ -e "$2" ] || [ -L "$2" ]; then
    printf '❌ 目标已存在，拒绝覆盖：%s\n' "$2" >&2
    return 1
  fi
  if git rev-parse --is-inside-work-tree >/dev/null 2>&1 && git ls-files --error-unmatch -- "$1" >/dev/null 2>&1; then
    git mv -- "$1" "$2" || return 1
  else
    mv -n -- "$1" "$2" || return 1
    [ ! -e "$1" ] || { printf '❌ 移动未完成：%s → %s\n' "$1" "$2" >&2; return 1; }
  fi
}
# SKILL 产物根 = {测试文档目录}/{项目名}/，其中 {测试文档目录}=docs/testing/{version}/（step-1-1 显式传入），{项目名} 由 SKILL 自定（无参数）。
# 定位 = 调用前时间锚 memory/.aidp/selftest-run-{version}.start 之后新写入的 .md 所在子目录，且必须恰好 1 个：
#   0 个 = 未产出；>1 个 = 同版本并发产物，无法判定归属 → 硬停，不猜测（隔离并发版本）。
START="memory/.aidp/selftest-run-{version}.start"
[ -f "$START" ] || { echo "❌ 缺调用前时间锚 $START（step-1-1 须先落锚再调 SKILL）"; exit 1; }
CANDS=$(find "docs/testing/{version}" -mindepth 2 -maxdepth 2 -type f -name '*.md' -newer "$START" \
  -not -path 'docs/testing/{version}/研发自测/*' -print 2>/dev/null | while IFS= read -r f; do dirname "$f"; done | sort -u)
N=$(printf '%s\n' "$CANDS" | sed '/^$/d' | wc -l | tr -d ' ')
if [ "$N" -ne 1 ]; then
  echo "❌ SKILL 产物定位失败：锚后新产物子目录 $N 个（须恰好 1；0=未产出，>1=并发版本，硬停）"
  printf '%s\n' "$CANDS"; exit 1
fi
V_TEST=$(printf '%s\n' "$CANDS" | sed '/^$/d')
DST_DIR="docs/testing/{version}/研发自测"
PLAN_DST="$DST_DIR/01_研发自测方案.md"   # 索引态方案在 01_（旧锚 00_研发自测方案.md grandfather 兼容）

# ① 用例落盘核验（索引态用例从 02_ 起；grandfather 旧布局用例在 01_/无前缀；归一前先广搜确认 SKILL 确有用例产出）
TESTCASE_ANY=$(find "$V_TEST" -type f \( -name "02_*自测用例*.md" -o -name "02_自测用例-总览.md" -o -name "01_*自测用例*.md" -o -name "01_自测用例-总览.md" -o -name "全量自测用例*.md" -o -name "增量自测用例*.md" -o -name "研发自测.md" \) 2>/dev/null | head -1)
if [ -z "$TESTCASE_ANY" ]; then
  echo "❌ Step 1 失败：dev-manual-testcase SKILL 未产出任何用例文档（索引态应有 02_全量自测用例.md / 02_增量自测用例.md / 02_自测用例-总览.md 之一）"
  echo "   - 可能原因：① SKILL 未被实际调用（漏触发）② SKILL 输出到错误目录 ③ SKILL 内部 QR 失败但未通知命令端"
  echo "   - 处置：暂停命令；用户核对 SKILL 输入参数后重跑 /sprint-selftest {version}（研发自测唯一入口，勿直调 SKILL——直调会跳过本落盘核验与目录归一）"
  exit 1
fi

# ② ★ 研发自测索引 + 方案 + 用例整体归一（适配 SKILL「文件命名总则」NN_ 前缀铁律）
#    索引态 SKILL 产物：00_索引.md（专职索引）+ 01_研发自测方案.md + 02_全量/增量自测用例.md|02_自测用例-总览.md + 03_~ 业务用例 + 98_ / 99_
#    输出在 {测试文档目录}/{项目名}/ 子目录、文件名已带 NN_ 前缀；命令端事后整体归一到 $DST_DIR/，
#    去 {项目名} 子目录、保留 NN_ 前缀不改名（★ 严禁把单文件用例改回无前缀的 全量自测用例.md——违反 SKILL「同目录所有文件一律带 NN_ 前缀」铁律）
#    （旧锚 grandfather：00_研发自测方案.md + 01_ 用例…；整目录搬迁保留原名，末尾兜底把 stale 00_ 方案归一到 01_）
PLAN_SRC=$(find "$V_TEST" \( -name "01_研发自测方案*.md" -o -name "00_研发自测方案*.md" \) -type f 2>/dev/null | head -1)
if [ -n "$PLAN_SRC" ]; then
  SRC_DIR=$(dirname "$PLAN_SRC")
  if [ "$SRC_DIR" != "$DST_DIR" ]; then
    mkdir -p "$DST_DIR" || exit 1
    for f in "$SRC_DIR"/*.md; do          # 整目录搬迁全部产物（含 00_索引.md / 01_研发自测方案.md / 02_~ 用例），NN_ 前缀原样保留
      [ -f "$f" ] || continue
      selftest_move "$f" "$DST_DIR/$(basename "$f")" || exit 1
    done
    [ -z "$(ls -A "$SRC_DIR" 2>/dev/null)" ] && rmdir "$SRC_DIR"   # 搬空后移除 SKILL 产物根（{项目名}/）
    echo "✅ 研发自测索引 + 方案 + 用例已整体归一到 $DST_DIR/（去 {项目名} 子目录、保留 NN_ 前缀）"
  fi
  # 归一到 SKILL 命名总则规范名：① 旧 SKILL 无前缀/带 {项目名}-v{版本} 后缀散文件 → 规范 NN_ 名（用例在 02_）；② 总览/单文件用例保留 SKILL 原名；③ stale 旧锚 00_方案归一到 01_（若已存在则冲突硬停）
  for f in "$DST_DIR"/*.md; do
    [ -f "$f" ] || continue
    case "$(basename "$f")" in
      全量自测用例-*)                       selftest_move "$f" "$DST_DIR/02_全量自测用例.md" || exit 1 ;;
      增量自测用例-*)                       selftest_move "$f" "$DST_DIR/02_增量自测用例.md" || exit 1 ;;
      02_自测用例-总览.md)                   : ;;   # 已是索引态规范名，保留
      02_*总览*.md)                         selftest_move "$f" "$DST_DIR/02_自测用例-总览.md" || exit 1 ;;
      00_研发自测方案.md)                    selftest_move "$f" "$DST_DIR/01_研发自测方案.md" || exit 1 ;;  # stale 旧锚归一到 01_；已有新方案则硬停
    esac
  done
  # 回写用例文档头部「自测方案来源」链接，统一指向归一后路径 01_研发自测方案.md（兼容 SKILL 历史命名后缀与旧锚 00_）
  grep -rlE '0[01]_研发自测方案(-[^.]+-v[^.]+)?\.md' "$DST_DIR" 2>/dev/null | while read f; do
    sed -i -E 's|0[01]_研发自测方案(-[^.]*-v[^.]*)?\.md|01_研发自测方案.md|g' "$f"
  done
fi
# ★ 方案缺失 = 硬阻断（与上方用例核验对齐）：缺方案直接拦截，不单依赖易被跳过的 Step 2 item 8
if [ ! -f "$PLAN_DST" ]; then
  echo "❌ Step 1 失败：未产出研发自测方案文档 \$PLAN_DST（dev-manual-testcase SKILL 第零步 0.2 强制生成、「自测方案对齐与引用闭环」维度不可豁免）"
  echo "   - 可能原因：① SKILL 第零步 0.2 被跳过（直奔用例生成）② SKILL 输出名/目录与命令端归一逻辑不匹配 ③ SKILL 内置多维度后检（含自测方案对齐维度，详见 SKILL.md）整段被跳过"
  echo "   - 处置：暂停命令；用户核对 SKILL 第零步是否真实落盘 01_研发自测方案.md 后重跑 /sprint-selftest {version}（研发自测唯一入口，勿直调 SKILL）"
  exit 1
fi

echo "✅ Step 1 落盘核验通过（专职索引 + 用例 + 研发自测方案均已落盘）"
```

**补充模式**（`--supplement={NN}`）：

```
额外 prompt 输入：
- 输入变更摘要（含 PRD + 原型变更）+ 各类补充文档（研发需求 / 设计 / 计划）
- 原研发自测用例.md（基线，只读）

skill 工作要求：只针对本次变更涉及的功能点输出新增 / 修订用例，未变功能不重复；原型变更会改变用例的"操作对象"和"预期现象"，必须重点对齐

★ 补充模式前置：SKILL 输出归一 + 主文档子目录化检查（按 `reference/core-conventions.md` 约定 15 铁律）

调 SKILL 之前命令端必须执行：

  # 补充模式在 SKILL 调用前独立执行，不能依赖上面的 bash 会话函数。
  selftest_move() {
    if [ -e "$2" ] || [ -L "$2" ]; then
      printf '❌ 目标已存在，拒绝覆盖：%s\n' "$2" >&2
      return 1
    fi
    if git rev-parse --is-inside-work-tree >/dev/null 2>&1 && git ls-files --error-unmatch -- "$1" >/dev/null 2>&1; then
      git mv -- "$1" "$2" || return 1
    else
      mv -n -- "$1" "$2" || return 1
      [ ! -e "$1" ] || { printf '❌ 移动未完成：%s → %s\n' "$1" "$2" >&2; return 1; }
    fi
  }
  V=docs/testing/{version}
  # ★ 第一步：历史扁平单文件兜底归位（历史项目的扁平 研发自测用例.md / 研发自测.md → 统一目录名 研发自测；
  #          当前流程 Step 1 已直接产出 研发自测/ 子目录 + NN_ 前缀产物，本步仅对旧布局升级生效，SKILL 内部无感知）
  if [ -f "$V/研发自测用例.md" ]; then
    selftest_move "$V/研发自测用例.md" "$V/研发自测.md" || exit 1
  fi
  if [ -d "$V/研发自测用例" ]; then
    selftest_move "$V/研发自测用例" "$V/研发自测" || exit 1
  fi
  # ★ 第二步：扁平单文件→子目录化（docs/testing/{version}/ 是"共享目录"，
  #          扁平单文件补充会污染父目录 → 强制子目录化；仅旧布局兜底，新流程目录已存在不触发）
  MAIN_SINGLE=$V/研发自测.md
  MAIN_DIR=$V/研发自测
  if [ -f "$MAIN_SINGLE" ] && [ ! -d "$MAIN_DIR" ]; then
    mkdir -p "$MAIN_DIR" || exit 1
    # ★ 用例主文档迁为 02_全量自测用例.md（索引态：00_ 索引 / 01_ 研发自测方案 / 用例从 02_ 起，约定 14/15 + 本命令 Step 1）
    selftest_move "$MAIN_SINGLE" "$MAIN_DIR/02_全量自测用例.md" || exit 1
    echo "✅ 已将单文件主文档 $MAIN_SINGLE 迁入子目录 $MAIN_DIR/02_全量自测用例.md（00_ 索引 / 01_ 方案 / 用例 02_，补充模式触发）"
  fi
  # ★ 第三步：历史根目录散落的补充文件（如 V0.X 的 docs/testing/V0.X/研发自测用例-补充-NN.md
  #          或 V0.X 的 研发自测-补充-NN.md）一并归位到子目录
  for f in "$V"/研发自测用例-补充-*.md "$V"/研发自测-补充-*.md; do
    [ -f "$f" ] || continue
    mkdir -p "$MAIN_DIR" || exit 1
    selftest_move "$f" "$MAIN_DIR/$(basename "$f")" || exit 1
  done

落盘：docs/testing/{version}/研发自测/<NN>_<业务主题>.md（文件名不带"补充"字眼，按 `reference/core-conventions.md` 约定 15 统一数字前缀规则 — NN = 内容主文档目录现存最大序号 + 1，用例从 02_ 起续编）
★ 一律在 研发自测/ 同目录平铺续编，严禁拆二级子目录：SKILL「文件命名总则」要求同目录 NN_ 前缀平铺，
  其硬门 check_testcase_format.py 只 glob("*.md") 非递归扫描，落进子目录的用例会整体逃检。
  用例数多时按 SKILL「多文件拆分」在同目录继续 03_/04_… 自增（拆分阈值与目标文件数以 SKILL 为准）。

回写：在研发自测**专职索引** `00_索引.md` 登记该增量行（类型=补充 + 生成时间；主文档行 = 方案 `01_研发自测方案.md` + 用例总览 `02_自测用例-总览.md`（多文件）/ `02_全量自测用例.md`（单文件）/ 历史 `00_研发自测.md`·`01_全量自测用例.md`（旧布局兜底）——★ 研发自测目录已对齐通用范式，导航锚 = `00_索引.md`（SKILL 第八步收尾产出，见本命令 Step 1）；`01_研发自测方案.md` §8「用例索引」段是方案↔用例的套件级业务导航，由 SKILL 维护，与 `00_索引.md` 文档族清单职责不同、并存不冲突。旧锚 `00_研发自测方案.md` grandfather 兼容识别）
新增用例 ID 全局唯一（继承原主文档的编号空间，往后递增）
```

**★ 分路：fresh 与补充模式互斥，各走各的归一块（⛔ 补充轮绝不执行上面的 fresh 归一块，它会整体搬迁并覆盖 00/01/02）**
- 无 `--supplement`（fresh）：执行上方「Step 1 落盘核验」+ 主归一块。
- 有 `--supplement={NN}`：只执行下方「补充模式归一块」。前置条件：fresh 基线 `研发自测/01_研发自测方案.md` 与 `00_索引.md` 已存在。

```bash
# [补充模式归一块] 仅 --supplement 调用；增量平铺续编进既有 研发自测/，不触碰已有 00/01/02 与已归一用例
selftest_move() {
  if [ -e "$2" ] || [ -L "$2" ]; then printf '❌ 目标已存在，拒绝覆盖：%s\n' "$2" >&2; return 1; fi
  if git rev-parse --is-inside-work-tree >/dev/null 2>&1 && git ls-files --error-unmatch -- "$1" >/dev/null 2>&1; then
    git mv -- "$1" "$2" || return 1
  else
    mv -n -- "$1" "$2" || return 1
    [ ! -e "$1" ] || { printf '❌ 移动未完成：%s → %s\n' "$1" "$2" >&2; return 1; }
  fi
}
V_ROOT=docs/testing/{version}
DST_DIR="$V_ROOT/研发自测"
IDX="$DST_DIR/00_索引.md"
PLAN_DST="$DST_DIR/01_研发自测方案.md"
START="memory/.aidp/selftest-run-{version}.start"
# 有效 QR 档位由 step-1-1 落盘（与时间锚同机制），本分片从该文件取回并校验，缺失/非法即停
QR_LEVEL_FILE="memory/.aidp/selftest-qr-{version}.level"
QR_LEVEL=$(cat "$QR_LEVEL_FILE" 2>/dev/null) || { echo "❌ 缺有效 QR 档位文件 $QR_LEVEL_FILE（step-1-1 须先落盘）"; exit 1; }
case "$QR_LEVEL" in scripts|critical|full) ;; *) echo "❌ QR 档位非法：'$QR_LEVEL'（须为 scripts|critical|full）"; exit 1 ;; esac
[ -f "$PLAN_DST" ] && [ -f "$IDX" ] || { echo "❌ 补充模式须先有 fresh 基线（$PLAN_DST / $IDX 缺失）"; exit 1; }
[ -f "$START" ] || { echo "❌ 缺调用前时间锚 $START（step-1-1 须先落锚再调 SKILL）"; exit 1; }
# 本次增量产物 = 锚后新写入、且位于版本目录下一层子目录（SKILL 自定名）中的 .md；须恰好 1 个子目录
CANDS=$(find "$V_ROOT" -mindepth 2 -maxdepth 2 -type f -name '*.md' -newer "$START" \
  -not -path "$DST_DIR/*" -print 2>/dev/null | while IFS= read -r f; do dirname "$f"; done | sort -u)
N=$(printf '%s\n' "$CANDS" | sed '/^$/d' | wc -l | tr -d ' ')
if [ "$N" -ne 1 ]; then echo "❌ 补充产物定位失败：锚后新产物子目录 $N 个（须恰好 1，硬停）"; printf '%s\n' "$CANDS"; exit 1; fi
SRC_DIR=$(printf '%s\n' "$CANDS" | sed '/^$/d')
# 增量用例 = 本次产物中排除索引 00_ 与方案 01_ 的文件（SKILL 产出的索引/方案不覆盖基线，只用于比对，不搬迁）
INCR=$(find "$SRC_DIR" -maxdepth 1 -type f -name '*.md' ! -name '00_*' ! -name '01_*' | sort)
[ -n "$INCR" ] || { echo "❌ 补充产物无增量用例文件（仅见索引/方案，不能作为增量）"; exit 1; }
# 续编序号 = 现存最大 NN + 1，且只增不覆盖
MAX=$(ls "$DST_DIR" | sed -nE 's/^([0-9]{2})_.*/\1/p' | sort -n | tail -1)
NEXT=$(( 10#${MAX:-01} + 1 ))
while IFS= read -r f; do
  [ -n "$f" ] || continue
  rest=$(basename "$f" | sed -E 's/^[0-9]{2}_//')
  NN=$(printf '%02d' "$NEXT")
  selftest_move "$f" "$DST_DIR/${NN}_${rest}" || exit 1
  # 索引仅追加登记行（append-only，不改已有行与交付清单块）
  printf -- '- 补充增量：%s_%s（类型=补充，生成时间=%s）\n' "$NN" "$rest" "$(date +"%Y-%m-%d %H:%M")" >> "$IDX"
  NEXT=$((NEXT + 1))
done <<< "$INCR"
rmdir "$SRC_DIR" 2>/dev/null || true
# 归一后校验：索引交付移交块仍可解析（与 fresh 同档）
python3 {{AIDP_HOME}}/skills/dev-manual-testcase/scripts/qr_orchestration.py parse-handoff "$IDX" --expect-level "$QR_LEVEL" || exit 1
echo "✅ 补充增量已续编进 $DST_DIR/（既有方案/用例/索引仅追加登记）"
```
