# /version — 版本管理命令（★）

## 执行身份与授权前置路由（先于本文其余动作）

本入口强制 formal，按 `{{AIDP_HOME}}/flows/sprint-dev/light-context.md` 解析并继承身份；脚本不替代原正式门。

`POLICY_ARGS` 仅新任务按 `light-context.md`「入口、继承与 grant revision」生成；嵌套只继承，后文每个动作先过该片围栏。

```bash
# EXECUTION_CONTEXT 来自入参；EXPLICIT_SPRINT 仅来自用户明确的 Sprint，不读 activeContext 推导。
CONTEXT_ARGS=()
if [ -n "${EXECUTION_CONTEXT:-}" ]; then
  CONTEXT_ARGS+=(--execution-context "$EXECUTION_CONTEXT")
else
  CONTEXT_ARGS+=(--version "{version}" "${POLICY_ARGS[@]}")
  for W in "${TASK_WRITE_SET[@]}"; do CONTEXT_ARGS+=(--write-set "$W"); done
  for AC in "${TASK_ACCEPTANCE[@]}"; do CONTEXT_ARGS+=(--acceptance "$AC"); done
  [ -z "${EXPLICIT_SPRINT:-}" ] || CONTEXT_ARGS+=(--sprint "$EXPLICIT_SPRINT")
fi
CONTEXT_RESULT=$(python3 {{AIDP_HOME}}/scripts/entry_context.py resolve --root . --entry version \
  "${CONTEXT_ARGS[@]}" --json) || exit $?
EXECUTION_CONTEXT=$(printf '%s' "$CONTEXT_RESULT" | python3 {{AIDP_HOME}}/scripts/aidp_json.py get execution_context) || exit $?
# 消费 resolve 返回的 execution_context 为 EXECUTION_CONTEXT，再路由。
python3 {{AIDP_HOME}}/scripts/entry_context.py route --root . --entry version \
  --execution-context "$EXECUTION_CONTEXT" --phase route --json
```

确认 `route=formal` 后只执行 `actions` 内的流程步骤；嵌套与重试传回同一 `--execution-context`，不从已有状态猜身份。

## formal 流程

你正在执行 `/version` 命令。显式规划公开document+static+docs-audit；状态只用于选择候选流程，不能自动取得发布/commit/push/deploy授权。已有repair/fast/QR缓存按原机制复用，不增第二清单。

参数：$ARGUMENTS
- 版本号（**必须**，格式 `V{major}.{minor}.{patch}`，例 `V0.1.0`）
- 第二参数（**可选**，自然语言）：用户可以传两类内容——
  - **规范里程碑名**（如 `"M1 MVP"` / `"M2：用户中心"`）→ 命令端按 `^M\d+` 正则判定为已规范，直接采用
  - **版本描述自由文本**（如 `"新增用户登录和权限管理"` / `"修复支付链路若干 bug"`）→ Step 2.1.5 把它作为最高优先级的派生依据，生成 `M{N}：<≤12 字摘要>` 格式的里程碑名

格式示例：
- `/version V0.1.0` — 规划新版本（里程碑由 Step 2.1.5 从研发需求/PRD 自动派生）或发布该版本（取决于 Step 1 模式决议）
- `/version V0.1.0 "新增用户登录与权限管理"` — 规划新版本（用户给了**版本描述**，命令端派生 `M{N}：<摘要>`）
- `/version V0.1.0 "M1 MVP"` — 规划新版本（用户给了**规范里程碑名**，直接采用）

## 可选 flag 清单

| flag | 用途 | 行为锚点 |
|------|------|---------|
| `--force-replan` | 强制重新执行规划链，跳过输入未变退出；不授权发布、删除 Sprint 历史或重新编号已启动任务 | Step 1 B-0 + `planning-3.md` |
| `--repair-planning` | 先计算缺失/无效目标、必要已存输入、索引/引用写集，再仅补目标；其余只读，失败保留成功产物与同指纹质量证据 | Step 1 B-0 + `planning-1.md` + `planning-3.md` |
| `--release` | 强制走版本发布流程（情况 B-3），即使输入未变 | [Step 1 模式决议](#step-1判断执行模式)（情况 B-3）+ [版本发布流程（情况 B-3）](#版本发布流程情况-b-3) |
| `--skip-audit` | 跳过 Step 2.4.7 版本规划产物全量审计（**唯一允许跳过审计的条件**） | [Step 2.4.7](../flows/version/planning-7.md) |
| `--no-tag` | 准发布模式：提交 + 推送 commit 但**不打 tag、不建版本分支**（供 `/sprint-autopilot` 调用；tag 与大写版本分支 `V{version}` 都留正式发布） | [Step 3.4 `--no-tag` 准发布模式](../flows/version/release-7.md) |
| `--unattended` | 无人值守上下文标记（`/sprint-autopilot` `/loop` 透传）：① Step 0 根目录产品输入归位**不弹 `AskUserQuestion`**，按默认动作直接移动并留痕；② Step 2.4.7 版本规划产物审计 `block` 时**不弹 `AskUserQuestion`**，自动修复 3 轮仍不过则返回 `audit-block` 失败信号交 autopilot 熔断；③ 发布路径白名单门按其既定无人值守分支处理（与 `--no-tag` 同属非交互 / 后台触发场景） | [Step 0](#step-0根目录产品输入归位检测prd--原型版本规划前置) + [Step 2.4.7](../flows/version/planning-7.md) |
| `--finalize-docs` | **发布期文档整理补跑模式（短路）**：只跑 Step **3.3.9.5**（收口开发期变更台账，⛔ 必须**先于** 3.3.10）+ 3.3.7（部署产物整理）+ 3.3.10（版本规划文档收敛）+ 3.3.11（全量详细设计重算）+ 3.3.13（代码内版本标识对齐复核），**跳过发布主流程 / 不打 tag**。用于此前发布时这几步因流程脆弱触发失败兜底被跳过后，**一键事后补齐**——读 `docs/audit/{version}/发布欠账.md` 定位欠账逐条补、补齐即勾销 | [`--finalize-docs` 补跑短路](#--finalize-docs-补跑短路发布期文档整理) |
| `--full-rebuild` | **强制全量重建 Step 3.3.11 全量详细设计**：跳过「变更范围增量」、对全部专题从零重算（等价旧覆盖式重算）。默认发布走**变更范围增量**（只重算本次动过的专题、其余前滚，见 `release-6.md`）；本 flag 用于**手动清增量漂移**或**首次建立全量基线**。可与正常发布 / `--finalize-docs` 叠加 | Step 3.3.11（`release-6.md` 变更范围增量重算） |
| `--reverse` | **反向整理历史版本文档（短路）**：已有代码、缺规划期文档的项目，据代码与提交历史给已发生的版本补需求 / 设计 / 计划 / 测试文档，产物首段标注「据代码与提交历史反向整理，非规划期产物」，用例结果恒为「未执行」、缺依据写「待确认」；版本边界按 git tag 或提交日期（`--from-tag/--to-tag` 或 `--since/--until`，缺省取该版本自己的 tag），提交前过证据校验。**不规划、不发布、不打 tag、不创建 Sprint**；不带本 flag 时 `/version` 行为不变 | [`--reverse` 反向整理短路](#--reverse-反向整理短路) + `flows/version/reverse.md` |
| `--rebuild-baseline` | **双轨部署基线补跑模式（短路，约定 37）**：只跑 Step 3.3.7.9（产出 `sql/全量/` + `配置文件/全量/` 全量轨 + 增量轨发布期校准 + `release_baseline_check.py` 机器门），**跳过发布主流程 / 不打 tag**。用于本步因**真实库或配置中心不可达**被跳过后事后补齐——全量基线依赖线上环境可达，发布当时未必满足；读 `docs/audit/{version}/发布欠账.md` 定位欠账，补齐即勾销 | Step 3.3.7.9（`release-4.md` D 部分双轨部署基线） |
| `--scale=S\|M\|L` | **显式指定需求规模档位**，覆盖 Step 2.4.1.5 自动判定（S 小/M 中/L 全套；控设计册数·用例数·task 是否分册，小需求不走大流程）。不带则据 REQ 数/页面数/是否建表自动判档 | Step 2.4.1.5（`planning-3.md` 需求规模档位判定门） |
| `--qr-level=scripts\|critical\|full` | **规划链 SKILL 内语义 QR 的分级**，原样透传给四个子命令（缺省 `critical`）：Critical 维度仍由 SKILL 自审，其余维度登记进各目录 `00_索引.md` 的移交清单、由 Step 2.4.7 统一审计并行接手；`full` = 全部维度留在 SKILL 内审（接入前的行为）。⛔ 任何档位机器门都全量跑、Critical 永不移交 | [Step 2.4.1–2.4.3.5](../flows/version/planning-3.md) + [`SKILL编排层接入.md`](../reference/SKILL编排层接入.md) |
| `--module-kind=interactive\|non_interactive\|auto` | 研发自测的模块类型，原样透传给 `/sprint-selftest`（**缺省 `auto`**）：`auto` = SKILL 逐模块读详细设计的「模块类型」字段，迁移工具 / 数据脚本 / 批处理 / CLI 等非交互模块改用「命令 + 前置数据 + 预期退出码 + 输出断言」简化模板，缺字段按页面模板；`interactive` = 一律页面模板；`non_interactive` = 一律简化模板。⛔ 规划链不自行判断 | [Step 2.4.3.5](../flows/version/planning-3.md) |
| `--fast` | **快速规划模式**（个人项目 / 迁移类项目）：`--qr-level` 未显式给出时取 `critical`、覆盖矩阵对任何档位都只对 P0 逐维展开；Step 2.4.7 **只跑** version-auditor 八项（Critical 硬门照旧），**不派**移交维度审计——移交清单留在各 `00_索引.md` 里即是快速模式的痕迹。⛔ 版本发布（情况 B-3）前必须结清（Step 3.1 会拦并补跑） | [Step 2.4.7](../flows/version/planning-7.md) + [Step 3.1](../flows/version/release-1.md) |

## 前置流程

**先做参数互斥检查**：`--force-replan` / `--repair-planning` 与 `--release` / `--no-tag` / `--finalize-docs` / `--rebuild-baseline` 同传即报错；`--reverse` 与上述任一规划 / 发布 flags 同传同样报错；先于下方短路及 Step 0 归位，禁止先改文件后才发现冲突。两个规划 flags 同传取 force。

**VCS 能力门（先于补跑短路和 Step 1）**：调用 `python3 {{AIDP_HOME}}/scripts/vcs.py mode` 取得 `vcs_mode=git|none`，`python3 {{AIDP_HOME}}/scripts/vcs.py user` 取得 `{user}`。`git` 保持原规划/发布流程；`none` 仍允许本地版本规划；`--finalize-docs` 只有能从可信本地发布台账核实未发布状态才允许本地整理，否则在任何文档改写前 fail-closed 并报告「无法核实已发布状态」，不得拿缺 tag 当未发布。其中 Git-only tag 核验、commit/push 均记 `unsupported:vcs-disabled`（非 passed），不得据此认定已发布。任何正式发布路径（含 `--release`、普通情况 B-3、`--no-tag` 准发布）的 tag/分支/push 在 `vcs_mode=none` 下一律 fail-closed：发布操作开始前退出，明确报告 `unsupported:vcs-disabled`，不写 `internal_released_at` 或发布完成标记、不得宣布已发布。`--rebuild-baseline` 在无 Git 时只可处理不依赖 tag 的未发布本地基线；无法确认是否已发布则停止，不改写可能已发布的产物。此门不改变 Git 模式的发布语义。

1. **{version}** ← 命令参数（显式提供，不从项目记忆文件读取）
2. **{user}** ← `python3 {{AIDP_HOME}}/scripts/vcs.py user`（唯一解析实现：显式 → 本地 Git 身份 → `AIDP_USER` → OS 用户；⛔ 别自己拼 `git config user.name`，无 Git 项目上会解析出另一个身份）
3. 校验 {version} 格式；不合法时按 `docs/init/06_版本与用户目录约定.md` 第 6 节话术重问。

## `--rebuild-baseline` 补跑短路（双轨部署基线，约定 37）

> 用于 Step 3.3.7.9 因**真实库或配置中心不可达**被跳过后事后补齐——全量基线依赖线上环境可达，
> 发布当时未必满足。当本次调用带 `--rebuild-baseline` 时**在 Step 1 模式决议之前短路**：

- **前置**：`{version}` 必须**已存在版本规划产物**（`docs/design/detail/{version}/` 或 `docs/plans/{version}/` 存在）；否则报错并退出。
- **★ 已发布版本保护**（本地 `python3 {{AIDP_HOME}}/scripts/release_scope.py --version "$VERSION" --json` 的 `released_tags` 命中本版本，或远端 `git ls-remote --tags origin` 命中 = 已打 tag；⛔ tag 识别一律经该脚本，**不要自己拼 glob**——本仓库的 tag 有**三种**风格〔`V*` / `release-V*` / `v*`，权威清单见 `flows/version/release-1.md`「tag 风格识别约定」〕，只认其中一种就会让这道保护被静默绕过、去改写一个**已发布**版本并移动已推送的 tag）：全量基线「随 tag 冻结」，补跑即改写已发布产物 → 走「改写已发布版本授权门」（发布路径白名单第 4 处，见 `release-1.md`）：**交互式**二选一（① 授权改写 ② 中止，改为新补丁版本补齐）；**无人值守拒绝执行**（登记 `release_debt.py add --step 3.3.7.9 --title "补跑被拒：版本已打 tag"` 后退出）。获授权后**采集基于实际发布 tag 对应代码**：从 `release_scope.py` 返回的 `released_tags` 中用其 `parse_version` 与目标版本匹配，保留原始 tag 名，用 `git rev-parse --verify "refs/tags/<实际tag>^{commit}"` 固定提交。多个匹配 tag 指向不同提交或仅远端存在且无法核实本地对象时，返回具体缺口，不猜 tag、不回退 HEAD。默认用 `git show <已核实commit>:<文件>` / `git ls-tree` 只读采集；仅用户另行明确授权创建 worktree 时才 `git worktree add --detach <临时目录> <已核实commit>`。改写产物授权不等于 worktree 授权（见 `{{AIDP_HOME}}/reference/agent-tools.md`），产物写回主工作区。
- **只跑一步**：**Step 3.3.7.9**（D 部分双轨部署基线 —— 产 `sql/全量/` + `配置文件/全量/` 全量轨
  + 增量轨发布期校准 + `release_baseline_check.py` 13 项机器门）。**跳过其余全部**
  （Step 0 ~ 3.3.7.8、3.3.8 ~ 3.3.13、3.4.x 发布提交/打 tag 一律不执行）。
- **★ 欠账驱动**：开始先读 `docs/audit/{version}/发布欠账.md`（若存在）定位本步被跳过的原因；
  补齐成功即 `release_debt.py resolve --version {version} --step 3.3.7.9` 勾销。
- **环境确认门**：Step 3.3.7.9 的「全量基线从哪个环境导出」确认门**照常弹**（属发布路径允许交互的
  四处结构化门之一，见 `release-1.md`）；`--unattended` 下按其既定无人值守分支处理。
- **提交**：`git commit` 前跑 `commit_gate.py --quiet`（无需 execution-context、不核 grant），再 `git add docs/deployment/{version}/` + commit（消息 `docs({version}): rebuild-baseline 补齐双轨部署基线`）+ 用户要求推送才推送本分支，**绝不打 tag、不建/不推版本分支**。推送：`aidp_config.py cicd-enabled` 退出 1（未启用）→ 只有 `git push`；已启用 → `git push` 之【前】存 `BASE_REF` 并只读 `python3 {{AIDP_HOME}}/scripts/classify_push.py --root . --base-ref "$BASE_REF"`（不落盘）；**分类缺失 / 命令失败 / `error=true` 一律按正式代码走 CICD 监听（fail-closed）**，纯文档变更才跳过监听。骨架参见 `release-7.md` **Step 3.4.3**（⛔ 不是 3.4.4 失败处置）。
  > 🔗 约定 24 提交前门禁同其余 commit 路径（单一信源 = 约定 24）。
- **完成播报**：打印本次产出的全量轨文件数 + 机器门 13 项结果 + 台账剩余未决项。

## `--finalize-docs` 补跑短路（发布期文档整理）

> 用于**发布时 Step 3.3.7 / 3.3.10 / 3.3.11 / 3.3.13 因流程脆弱触发失败兜底被跳过**后，一键事后补齐——不必重跑整个 `/version`、不重新打 tag。当本次调用带 `--finalize-docs` 时**在 Step 1 模式决议之前短路**：

- **前置**：{version} 必须**已存在版本规划产物**（`docs/design/detail/{version}/` 或 `docs/plans/{version}/` 存在）；否则报错「{version} 尚未规划，请先 `/version {version}` 规划/发布」并退出。
- **★ 已发布版本保护**：`vcs_mode=none` 时，在读取欠账或改写任何文件之前先核对项目记忆中的版本状态与 baseline `internal_released_at`、本地发布台账；任一显示已发布或互相矛盾、缺失而无法核实已发布状态 → fail-closed 退出并报告 `unsupported:vcs-disabled`，不执行五步、不勾销欠账（不能用无 tag 推断未发布）。仅有明确一致的「未发布」本地状态才可做本地文档整理，Git 提交/推送记 skipped。`vcs_mode=git` 时已打 tag 同 `--rebuild-baseline` 的「已发布版本保护」——交互式先过改写授权门、无人值守拒绝执行并登记欠账；获授权后各步以实际 tag 对应的已核实 commit 为事实源，沿用上方 `--rebuild-baseline` 的 tag 解析与只读采集方式；worktree 仍须另有用户显式授权。
- **只跑五步、按序**：① **Step 3.3.9.5**（收口开发期变更台账 —— ⛔ 必须先于 3.3.10，否则台账内容赶不上主文档合并）② **Step 3.3.7**（部署产物整理完善——A/B/C 三部分，**B/C 独立强制执行**，见其解耦说明）③ **Step 3.3.10**（版本规划文档收敛——历史归一 + 取代链消解 + 族级/项级粒度合并）④ **Step 3.3.11**（全量详细设计重算——**默认变更范围增量**〔只重算动过的专题、其余前滚，见 `release-6.md`〕，可叠 `--full-rebuild` 强制全量；带 `--no-tag` 时同正式发布口径跳过，纯 `--finalize-docs` 视为正式补跑、执行）⑤ **Step 3.3.13**（代码内版本标识对齐复核——补跑场景下**只复核 + 更新台账状态**，不自动改代码〔改代码须回正式发布的交互式确认门〕）。**跳过**其余全部（Step 0 ~ 3.3.5、Step 3.3.8/3.3.9/3.3.12bis、Step 3.4.x 发布提交/打 tag）。
- **★ 欠账驱动**：开始先读 `docs/audit/{version}/发布欠账.md`（若存在）——**优先补齐其中登记的跳过项**（按「精确定位」逐条处理），补齐成功即 `release_debt.py resolve` 勾销对应步骤；台账不存在则对四步全量重跑一遍（幂等：已整理干净的族/产物 no-op、不重复动）。
- **提交**：本短路 `git add` 四步产物 + `commit_gate.py --quiet`（无需 execution-context、不核 grant）+ commit（消息 `docs({version}): finalize-docs 补齐发布期整理`）+ 用户要求推送才 `git push` 本分支，但**绝不打 tag、不推送 tag、不建/不推版本分支**（tag 与大写版本分支都仍由正式 `/version {version}` 管控）。推送：未启用 CICD（`aidp_config.py cicd-enabled` 退出 1）→ 只有 `git push`；已启用 → `git push` 之【前】存 `BASE_REF`，只读 `classify_push.py --root . --base-ref "$BASE_REF"`；分类缺失 / 失败 / `error=true` 按正式代码走 CICD 监听（fail-closed），纯文档变更才跳过监听。
  > 🔗 **约定 24 提交前门禁（本命令所有 commit 路径通用）**：退出码 3/4 = 本轮结束前有义务未落地（约定22仅真实登记异常修正；台账积压不自动派收口Agent；CICD 已启用时的 commit 提示行 → 现场补监听），不是禁止 commit；单一信源 = 约定 24。
- **无人值守**：`--finalize-docs --unattended` 下五步失败兜底走无人值守分支（WARN + 台账登记、不弹窗）。
- **完成播报**：打印本次补齐结果（收敛 N 族 / 全量重算成功与否 / 部署产物完善项）+ 台账剩余未决项（仍需人工处理的「待人工合并清单」）。

## `--reverse` 反向整理短路

> 给**已发生的版本**事后补文档（已有代码、缺规划期产物的项目）。当本次调用带 `--reverse` 时**在 Step 0 / Step 1 之前短路**，不进规划、不进发布。

- **第一动作 = `Read` `{{AIDP_HOME}}/flows/version/reverse.md`**，逐步执行 R0–R6，不凭本段略过。
- 边界：`--from-tag T --to-tag T` 或 `--since YYYY-MM-DD --until YYYY-MM-DD`，缺省取该版本自己的 tag；取不到边界时交互式询问、无人值守停止，⛔ 不猜。
- 铁律：产物首段带「据代码与提交历史反向整理，非规划期产物」（与 `commit_gate.py` 的豁免同一标记）；用例结果恒为「未执行」，缺依据写「待确认」；已存在的规划期产物不覆盖；不碰 Sprint / 版本历史 / baseline / tag。
- 确定性部件：`python3 {{AIDP_HOME}}/scripts/version_reverse.py --root . window|nav|check --version {version}`（边界解析 / 新建版本目录补导航 README / 证据校验：类与文件存在性、测试结果值、凭据泄漏，`internal` 项目的凭据项降为 INFO）；`check` 退出 0 才可提交。

## 发布期整理欠账台账（`docs/audit/{version}/发布欠账.md`）

> **★ 失败兜底可追溯铁律（消除"静默跳过、长期欠账"）**：Step 3.3.7（部署整理）/ **3.3.7.9（双轨部署基线）** / **3.3.9.5（台账收口）** / 3.3.10（文档收敛）/ 3.3.11（全量重算）/ **3.3.12bis（零残留断言总闸）** / 3.3.13（版本标识对齐）的**任一失败兜底（WARN 跳过）都必须登记到** `docs/audit/{version}/发布欠账.md`——**绝不只在终端 WARN 一句就过**。发布报告 Step 3.6 引用本台账，`--finalize-docs` 读本台账驱动补跑。

**登记时机**：上述任一步骤的**某项 / 某族**因守恒失败 / 语义无法机械收敛 / 联动删除引用不一致 / 解析异常 / 编号冲突无法自动重编 / **代码内自报版本与发布版本不一致（无人值守下不自动改）**而被跳过时登记一条。

**读写唯一入口 = `python3 {{AIDP_HOME}}/scripts/release_debt.py`**（⛔ 不手写 `echo >>`；条目格式、幂等、状态字段均由脚本保证）：

| 动作 | 命令 |
|---|---|
| 登记（同一 step+title 未决时只刷新时间戳） | `release_debt.py add --version {version} --step <步骤> --title "<跳过项>" --note "<原因>" --locate "<精确定位>" --impact "<影响>" --redo "<补跑命令>"` |
| 勾销（补跑成功后） | `release_debt.py resolve --version {version} --step <步骤> [--title "<跳过项>"]` |
| 数未决（Step 3.6 顶部欠账块 / 补跑短路开场） | `release_debt.py list --version {version} --open --json` |
| 终态落账门（Step 3.4.1 提交前，`release-7.md`） | `release_debt.py gate --version {version} [--no-tag] --register-missing` —— 关键产物（全量部署基线 / 全量详细设计）缺失且台账无对应条目时当场补登记，堵「跳过了却没留账」 |

**未决条目在发布报告顶部醒目提示**「⚠️ 本版本有 N 项发布期整理欠账未决，见 `docs/audit/{version}/发布欠账.md`，可 `/version {version} --finalize-docs` 补齐」。**无欠账则不生成台账文件**（避免噪音）。

## 两类跳过铁律（全命令通用）

> ### ★ item 8：两类跳过铁律（"留痕跳过"是低阻力路径，绝不让 AI 优先走）
> 任何"本应做却没做"的动作，落跳过前**先分类**——分类决定合规出口，**严禁一律"留个痕就跳过"**（留痕对 AI 是低阻力路径 + autopilot「绝不停下来问」铁律进一步压低询问倾向，二者叠加会把"用户本可决策的事"静默跳掉）：
> - **第一类·技术性不可用**（外部服务不可达 / 平台接口返回失败 / DB 直连不通 / CICD 提供方 CLI·凭据不可用等，**当前客观无法完成、无用户可选替代**）→ **留痕跳过合规**：终端 WARN + 报告写原因 + 补跑命令，继续主流程。
> - **第二类·存在用户可决策替代**（换部署方式 / 暂停等待部署完再测 / 补建缺失配置 等，**用户一句话就能定**）→ **不得自行留痕跳过**：**交互式**必须 `AskUserQuestion` 把替代项列给用户选（补建 / 换方式 / 跳过+写清理由）；**无人值守**（`--no-tag`/`--unattended`）→ 记 baseline `versions.{V}.builds[current_build].decidable_skips[]`（结构化一条，如 `post-release-accrue-defaulted-patch`）**转 needs_human 上浮**（ceremony-gate 3f 收尾显式列出、要求人工确认），**不静默记进 `activeContext.md` 了事**。
> - **判定速记**：问一句"用户在场能不能一句话给出别的做法？" 能 → 第二类（问 / 上浮）；不能（纯客观卡住）→ 第一类（留痕跳过）。拿不准按第二类处理（宁可上浮不可静默）。
> - **★ 外部依赖未就绪 ≠ 技术性不可用**（高频误判，默认判**第二类**）：只要用户能去联系对方 / 换方案 / 接受降级，就是第二类。跳过说明里出现「需要第三方改 / 另一仓得先改 / 等待对方发版 / 主程序尚未注入 / 接口还没提供 / 等外部团队」等触发词 → **不得**按第一类静默留痕，必须 `AskUserQuestion` 或（无人值守）记 `decidable_skips[]` + `needs_human` 上浮。第一类只留给"当前客观无法完成、且无任何用户可选替代"（如外部服务整体不可达、凭据彻底失效）。**Why**：把"对方还没做"当"技术上做不到"，结果是把一个用户一句话就能推进的事静默吞掉——而这类依赖往往正是本次交付的前置。

## Step 0 前置组

### Step 0：根目录产品输入归位检测（PRD / 原型，版本规划前置）

> 在 Step 2.0 扫描版本输入（`docs/requirements/{version}/产品提供/` + `docs/prototype/{version}/`）之前，先检测产品是否把 **PRD 文档 / 原型代码目录** 直接放在**项目根目录**（尚未归入 AIDP 目录）；检测到则**经用户确认后移动**到本版本对应目录，让后续步骤直接读到。与 `/aidp-code-engineer` init Step 1.1.5 同源逻辑（同套检测/分流/移动规则）。

```bash
VER="{version}"   # 命令参数，已知
# PRD 候选：根目录文件，名字含 prd/需求/产品/requirement + 文档扩展名（排除 AIDP 自身文档）
PRD_HITS=$(find . -maxdepth 1 -type f \
  \( -iname "*prd*" -o -iname "*需求*" -o -iname "*产品*" -o -iname "*requirement*" \) \
  \( -iname "*.md" -o -iname "*.markdown" -o -iname "*.docx" -o -iname "*.doc" -o -iname "*.pdf" \) \
  2>/dev/null | sed 's|^\./||' | grep -viE "^(README|版本变更历史|版本更新日志)")
# 原型目录候选：根目录目录，名字含 prototype/原型/mockup/高保真/ui-prototype（排除 AIDP/标准目录）
PROTO_HITS=$(find . -maxdepth 1 -type d \
  \( -iname "*prototype*" -o -iname "*原型*" -o -iname "mockup*" -o -iname "*高保真*" -o -iname "ui-prototype*" \) \
  2>/dev/null | sed 's|^\./||' | grep -vE "^(docs|code|node_modules|env|memory|\.)")
```

- `PRD_HITS` 与 `PROTO_HITS` 均空 → **跳过本步**，直接进 Step 1。
- 有命中 + **交互式** → 用 `AskUserQuestion` 列出命中清单 + 目标路径（PRD→`docs/requirements/{version}/产品提供/`；原型→`docs/prototype/{version}/code/` 或 `mockup/`），让用户选 **移动 / 复制 / 跳过**（默认**移动**；命中清单逐项可剔除误判）。
- 有命中 + **无人值守**（`--unattended` / `--no-tag` / `LOOP_UNATTENDED`）→ ⛔ **绝不弹 `AskUserQuestion`**：按默认动作**直接移动**、打印归位清单、并在 Step 2.8 报告「产品输入归位」段逐条留痕（含误判可回退的原路径）。**Why**：产品把 PRD/原型丢在仓库根正是本步存在的理由、也是 autopilot 场景的典型动作；这里裸露一个问询会让 `/loop 10m /sprint-autopilot --unattended --no-loop` 的**首个 tick** 就停在无人可答处——而本步排在 Step 1 模式决议之前，规划/发布两条路径必经。
- 用户确认 **移动** 后执行（`git mv` 优先保历史、失败回退 `mv`；目标已存在则跳过不覆盖；选「复制」则把 `git mv ... || mv` 换 `cp -r`、根目录保留原件）：

```bash
mkdir -p "docs/requirements/${VER}/产品提供" "docs/prototype/${VER}/code" "docs/prototype/${VER}/mockup"
# PRD → 产品提供/
echo "$PRD_HITS" | while IFS= read -r f; do
  [ -z "$f" ] && continue
  dest="docs/requirements/${VER}/产品提供/$(basename "$f")"
  [ -e "$dest" ] && { echo "⚠️ 目标已存在，跳过不覆盖：$dest"; continue; }
  git mv "$f" "$dest" 2>/dev/null || mv "$f" "$dest"
done
# 原型目录 → 按多数扩展名分流 code/（前端代码）或 mockup/（图片/PDF/设计源），整目录搬迁保留子结构
echo "$PROTO_HITS" | while IFS= read -r d; do
  [ -z "$d" ] && continue
  code_n=$(find "$d" -type f \( -iname "*.html" -o -iname "*.vue" -o -iname "*.jsx" -o -iname "*.tsx" -o -iname "*.js" -o -iname "*.ts" -o -iname "*.css" -o -iname "*.wxml" -o -iname "*.wxss" \) 2>/dev/null | wc -l)
  img_n=$(find "$d" -type f \( -iname "*.png" -o -iname "*.jpg" -o -iname "*.jpeg" -o -iname "*.gif" -o -iname "*.svg" -o -iname "*.pdf" -o -iname "*.fig" -o -iname "*.sketch" -o -iname "*.xd" \) 2>/dev/null | wc -l)
  [ "$img_n" -gt "$code_n" ] && sub=mockup || sub=code
  dest="docs/prototype/${VER}/${sub}/$(basename "$d")"
  [ -e "$dest" ] && { echo "⚠️ 目标已存在，跳过不覆盖：$dest"; continue; }
  git mv "$d" "$dest" 2>/dev/null || mv "$d" "$dest"
  [ "$sub" = code ] && [ "$img_n" -gt 0 ] && echo "ℹ️ $dest 含 $img_n 个图片/PDF，如属高保真设计稿可手动移到 docs/prototype/${VER}/mockup/"
done
```

- commit已授权时移动后随版本规划产物一并提交（或单独 `chore(归位): 根目录 PRD/原型 → AIDP {version} 目录`）。
- **不自动判定的兜底**：根目录若有名字未命中、但含大量 `.html/.vue/.jsx` 的目录（疑似 vibe coding 导出原型），**只在确认问询里列出供用户人工勾选**，不自动归类。

> 📎 **本文档章节体系过渡说明**：`Step N` 连续编号**只覆盖到 Step 1 为止**（Step 0 前置组 → Step 1 判断执行模式，线性必经）。Step 1 决议出分支后，本文档改按**分支流程章节**组织——「版本规划流程（情况 A / B-2）」「版本发布流程（情况 B-3）」「情况 C：版本已发布」；各分支内部的 `Step 2.x` / `Step 3.x` 编号在其**外置分片**（`{{AIDP_HOME}}/flows/version/planning-N.md` / `release-N.md`）内延续，本文档只保留骨架索引表。下方「角色：PM Agent」是贯穿全流程的角色声明，不占 Step 序号。

## 角色：PM Agent

读取 `{{AIDP_HOME}}/agents/pm.md` 获取角色定义。

## Step 1：判断执行模式

读取以下文件判断 {version} 的当前状态：
1. `memory/{version}/{user}/progress.md` 的「版本历史」表格（若存在）
2. 项目记忆文件（`agent_env.py memory-file` 取路径）的「当前状态」区域
3. `memory/{version}/.aidp-inputs-snapshot.json`（上次 /version 运行时记录的**全部输入文件**——PRD 与原型——的 sha256 快照，详见 Step 2.0）
4. **当前输入实测**：
   - PRD：`docs/requirements/{version}/产品提供/**/*.md`
   - 原型：`docs/prototype/{version}/code/**/*`（HTML/Vue/JSX/CSS 等）+ `docs/prototype/{version}/mockup/**/*`（PNG/JPG/PDF/Figma 导出等）

模式决议：

先剥离所有已登记 flags，再解析版本号和可选描述；flags 不得当成里程碑。规划 flags 与 `--release` / `--no-tag` / `--finalize-docs` / `--rebuild-baseline` 冲突时在任何改写前报参数冲突。已发布状态优先保护：规划 flags 不授权改写已发布产物，返回 `released-version`，不能落入重新发布。

- **情况 B-0：显式规划意图或规划缺件**：目标未发布，`--force-replan` → `replan` 模式；否则 `--repair-planning` 或六类产物缺任一 → `repair` 模式。两者**优先于输入快照未变的 B-1**；六类判据同 `planning-5.md` 三步落盘自检（需求/详设/计划/自测用例/自测方案/测试环境与账号）。无任何内容主文档时转 fresh；部分缺失/无效则先用 `planning_state.py scope` 算目标，按 `planning-3.md` 精确补件；强制重规划跑完整链。存在 `.planning-state.json` 时必须读 `planning_state.py --root . --version {version} status`；五环节未完成/失效，或仍有 QR handoff、计划占位引用时同样进入恢复，不能因六类文件存在走 B-1。恢复只执行失败/失效阶段，成功支输出 `reused`；没有内容补件时只补映射/回填/验证或未结审查。输入实际变化且同时缺件时先 repair，再用原快照差异执行 B-2，二者都成功才更新快照。`--release` 的发布决议独立于缺件探测，不被自动改成规划。
- **情况 A：目录与历史均不存在** → 执行**版本规划**流程（**fresh 模式** — 全量生成 6 类主文档）
- **情况 B-1：版本已存在 + 状态「🚧 开发中」 + 输入全部未变**（PRD + 原型 + **代码结构性文件** sha256 三类都与快照全等）且六类产物齐全、无未完/失效规划阶段或 QR handoff/占位引用、无规划 flags、无发布请求 → 提示"输入未变且规划产物齐全；重规划可用 `--force-replan`，补件可用 `--repair-planning`"并退出
- **情况 B-2：版本已存在 + 状态「🚧 开发中」 + PRD 或原型或代码结构已变**（**任一来源 sha256 不等**，或快照不存在但当前已有输入文件 + 至少一份主文档存在）→ 执行**版本规划增量流程（补充模式）**：产出 `NN_<业务主题>.md` 系列增量文档（文件名不带"补充"字眼），并在各目录 `00_索引.md` 登记（类型=补充 + 生成时间）；**绝不覆盖已有主文档**
  - 触发源含**代码变更**（无 PRD/原型变更但 sprint-dev 累进产生的新接口/表/页面）→ 走 sprint-design Step 0.3 四象限「③ 代码超前-补写」路径，dev-logic-architect 把代码现状反向追平为设计补充文档
- **状态「🟡 已准发布（未打 tag）」**（`--no-tag` 准发布写入）：在 A / B-1 / B-2 / B-3 判定中**与「🚧 开发中」等同**，⛔ 不算已发布、不进情况 C；正式 `/version {version}` 即按 B-3 首次打 tag
- **情况 B-3：版本已存在 + 状态「🚧 开发中」 + 用户希望按发布流程跑**（通过显式 `--release` 参数或输入未变 + 用户在交互中选择"发布版本"）→ 执行**版本发布**流程
- **情况 C：版本已存在且状态为「✅ 已发布」** → **重新发布（re-release）**：⛔ **先过改写授权门、再动任何文件**（白名单第 4 处前移到本入口：3.3.x 会重写已发布文档、3.4.1 提交、3.4.3 推送，授权放在其后等于先改后问）——**交互式**二选一（① 授权重新发布 → `baseline_edit.py --version {version} set release_force_authorized 1` 后走 B-3；该授权**一次性**，Step 3.4.3 首次推送前原子消费（本次保护降级在同一执行块内完成）；② 中止，改用新补丁号）；**无人值守**拒绝重新发布、直接退出（不改写任何已发布产物）。并置 `REPUBLISH=1`——自动关闭所有未关闭 Sprint、重跑发布产物、**强制重打 tag（`git tag -f`）+ 强制重建版本分支（`git branch -f`）** 指向本次新发布提交 + 强制推送（`git push -f`）；终端 WARN 记「重新发布 {version}：tag/分支已移动到新提交」。（若只想补充设计而非重新发布 → 另开版本号 `/version V?.?.?`。）

判定优先级：参数冲突 / 已发布保护 → 显式发布 B-3 → B-0（replan / repair）→ A → B-1（无操作）→ B-2（补充）→ 交互发布 B-3。普通已发布调用按 C 授权门处理；规划 flags 绝不进入 C。

> 📌 **模式决议只看 `{version}` 自身状态，不看其它版本是否已发布（中间过渡版本合法）**：用户在当前版本**尚未发布**时直接跑 `/version {下一版本号}` 开始下一版规划，是**合法操作**——这本身即声明"当前版本属中间过渡版本、不需要正式发布"。**照常按上表决议并规划，绝不询问"要不要先发布上一版"、不阻塞、不自行补发布、不记欠账**（约定 2 细则「中间过渡版本」）。规划期需要"上一版本"时取**上一迭代版本**（含未发布的过渡版本），口径见 Step 2.4.7；发布期的对外对比基准仍取上一**已发布**版本。

**分支 → 流程章节对照**（消除读者推断）：

| 决议分支 | 进入流程 | 本文档章节 |
|---------|---------|-----------|
| 情况 B-0 | 版本规划（repair 补件 / replan 强制） | 从 `planning-1.md` Step 2.0 的模式分流开始 |
| 情况 A | 版本规划（fresh 全量） | [版本规划流程（情况 A 全量 / B-2 补充）](#版本规划流程情况-a-全量--b-2-补充) |
| 情况 B-1 | 无操作退出 | 上文 Step 1（提示"输入未变"后退出，无后续 Step） |
| 情况 B-2 | 版本规划增量（补充模式） | [版本规划流程（情况 A 全量 / B-2 补充）](#版本规划流程情况-a-全量--b-2-补充) 的补充模式分支 |
| 情况 B-3 | 版本发布 | [版本发布流程（情况 B-3）](#版本发布流程情况-b-3) |
| 情况 C | 重新发布（re-release；入口先过改写授权门，未授权即退出） | [情况 C：版本已发布](#情况-c版本已发布) |

**补充模式提示用户**：进入 B-2 时，命令端必须先向用户播报：
- 检测到 PRD 变更的具体文件清单（含 sha256 前 8 位差异）
- 检测到原型变更的具体文件清单（含 sha256 前 8 位差异 + 区分代码原型 / 高保真）
- 即将进入"补充模式"，将产出 `NN_<业务主题>.md` 补充文档
- 不会覆盖任何已存在的主文档
- 用户可输入 "abort" 中止；任何其他输入即视为确认

---

## 版本规划流程（情况 A 全量 / B-2 补充）

> ⛔⛔ **详细步骤已外置为 10 个分片、进入版本规划流程的【第一动作】= 按需加载**：Step 2.0–2.8 的完整步骤外置到 **`{{AIDP_HOME}}/flows/version/planning-1.md` … `planning-8.md` / `planning-3b.md` / `planning-7b.md`**（每片 ≤20KB）。**按 Step 进度依次 `Read` 对应分片、逐项执行**——下方骨架表的「分片」列给出每组 Step 落在哪一片；**权威判定一律以对应分片正文为准，绝不凭骨架或记忆略过任一子步骤/硬门**。进入本流程先 `Read planning-1.md` 起步，随 Step 推进再 `Read` 后续分片。
>
> ⛔ **关键硬门（详见 `planning-7.md`）**：Step 2.4.7「版本规划产物全量审计」是**强制执行铁律**——独立子 Agent 隔离上下文跑 8 项审计（含 Critical 硬门 C-4/C-5/F/G），唯一合法跳过 = `--skip-audit`，且 **Step 2.5.0 有确定性落地门**（`check_version_audit_landed.py`）核验它真的产出过报告；补充模式（B-2）绝不覆盖主文档、只产 `NN_<业务主题>.md` 增量并登记 `00_索引.md`。

**版本规划流程子步骤骨架 + 分片索引（详见对应 `planning-N.md`）**：

| 子步骤 | 作用（一句话） | 分片 |
|---|---|---|
| **2.0** | ★ 输入快照管理（PRD/原型 sha256，检测中途改动触发补充模式） | `planning-1.md` |
| **2.1** | 校验参数 + 第二参数分流 | `planning-1.md` |
| **2.1.5** | ★ 自动派生里程碑名称（AUTO_NO_HINT / AUTO_FROM_HINT） | `planning-1.md` |
| **2.2** | 读取上下文 | `planning-2.md` |
| **2.3** | 创建版本目录骨架（含 requirements 标准子目录 + 散落 PRD 自动归位） | `planning-2.md` |
| **2.3.9** | 规划运行计量（`aidp_run_metrics.py`）+ 共享代码事实快照（`version_fact_snapshot.py`）★ 不参与质量判定 | `planning-2.md` |
| **2.4** | ★ 协调调用四个文档生成步骤（requirements/design/plan/selftest） | `planning-2.md` |
| **2.4.0** | 生成输入变更摘要（仅补充模式 B-2） | `planning-2.md` |
| **2.4.0.8** | ★ 上游契约待确认点前置提取（fresh / 补充**两种模式都执行**；非阻塞）| `planning-2.md` |
| **2.4.1–2.4.3.5** | 调 /sprint-requirements → /sprint-design → /sprint-plan → /sprint-selftest | `planning-3.md` |
| **2.4.3.5 生成恢复** | 五阶段持久结果、输入指纹与单支失败恢复 | `planning-3b.md` |
| **2.4.4** | ★ 产物归一 + `00_索引.md` 维护（约定 15） | `planning-4.md` |
| **2.4.5 / 2.4.5.5 / 2.4.5.6** | 串联说明 + 索引补充登记 + 结论取代传播（补充模式） | `planning-5.md` |
| **2.4.6** | ★ 关联文档交叉引用校验 | `planning-6.md` |
| **2.4.6.5** | ★ 调用前机械预检：`version_preflight.py` 聚合各阶段确定性检查器的真实结果（⛔ 未执行/空扫描/空输出一律不算通过；⛔ 不替代 2.4.7 独立审计）| `planning-7.md` |
| **2.4.7** | ⛔ ★ 版本规划产物全量审计（独立子 Agent；强制铁律；唯一跳过 `--skip-audit`） | `planning-7.md` |
| **2.4.7 质量证据** | artifact/维度 owner、同指纹复用、合并移交派单与结清 | `planning-7b.md` |
| **2.5.0** | ⛔ ★ 审计落地门：`check_version_audit_landed.py` 确定性核验 2.4.7 真的产出过审计报告（⛔ 「跑了」与「没跑」在终端上同形，只能靠机器判）；**规划链专属**——反向整理（`--reverse`，带 `据代码与提交历史反向整理，非规划期产物` 标注）的版本不适用，发布期亦不核此项（发布只核 QR 移交） | `planning-8.md` |
| **2.5 / 2.6** | 初始化 progress.md / activeContext.md | `planning-8.md` |
| **2.7 / 2.7.3 / 2.7.5** | 更新项目记忆文件当前版本 / ★ 同步代码内本应用版本号（`pom.xml`·`package.json`·`Dockerfile` 等构建描述符随版本号 bump 自动改齐）/ 更新 PRD 快照 | `planning-8.md` |
| **2.7.4** | ★ 收口**上一版本**遗留的开发期变更台账（约定 22 攒批级联 · 收口点 2）| `planning-8.md` |
| **2.8** | 输出规划报告 | `planning-8.md` |

> 收口：Step 2.8 完成 → 版本规划结束（回主流程）。**执行前务必已按 Step 进度 Read 对应 `planning-N.md` 并逐项完成。**

---

## 版本发布流程（情况 B-3）

> 对应 Step 1 模式决议的 **B-3 分支**（版本已存在 + 状态「🚧 开发中」 + 用户经 `--release` 或交互选择"发布版本"）。B-1 无操作退出 / B-2 走补充模式（上方版本规划流程）/ B-3 才进入本节正式发布。

> ⛔⛔ **详细步骤已外置为 10 个分片、进入版本发布流程的【第一动作】= 按需加载**：交互式发布决策纪律 + tag 风格识别约定 + Step 3.1–3.6 的完整步骤外置到 **`{{AIDP_HOME}}/flows/version/release-1.md` … `release-7.md` / `release-4b.md` / `release-7b.md` / `release-7c.md`**（每片 ≤20KB；Step 3.5/3.6 切分到 `release-7b.md`、Step 3.4.4 失败处置切分到 `release-7c.md`）。**按 Step 进度依次 `Read` 对应分片、逐项执行**——下方骨架表的「分片」列给出每组 Step 落在哪一片；**权威判定一律以对应分片正文为准，绝不凭骨架或记忆略过任一子步骤/硬门**。进入本流程先 `Read release-1.md` 起步（决策纪律 + tag 约定 + 前置检查），随 Step 推进再 `Read` 后续分片。
>
> ⛔ **关键硬门（详见 `release-1.md`）**：**交互式发布 = 全量执行**——发布一经启动即全量跑完 Step 3.1 → 3.6，中途绝不弹「是否继续 / 是否发布 / 要不要先验证」；允许交互的结构化门共**四处**（3.1 P0 强制发布确认 / 3.3.7.9 全量基线环境 / 3.3.13 版本标识**复检仍不一致**那一格 / **3.4.2.2 移动已发布 tag 的授权门**，白名单单一信源见 `release-1.md`）；⛔ 每次 `AskUserQuestion` 前须先指名它是白名单哪一项，指不出来即违规（前置自检见 `release-1.md`）

**版本发布流程子步骤骨架 + 分片索引（详见对应 `release-N.md`）**：

| 子步骤 | 作用（一句话） | 分片 |
|---|---|---|
| **⛔ 交互式发布 = 全量执行** | 决策纪律铁律 + 允许交互的穷举白名单 + 默认处置优先级 | `release-1.md` |
| **tag 风格识别约定** | 三种 tag 命名风格全覆盖取最新（供 3.3.5/3.4.2/2.4.7 引用） | `release-1.md` |
| **3.1** | 前置条件检查（未关闭 Sprint 自动关闭；P0 强制发布确认门；只核规划期 QR 移交结清，⛔ 不核 2.4.7 审计报告） | `release-1.md` |
| **3.2 / 3.3 / 3.3.5** | 收集版本信息 / 更新版本历史表格 / 生成版本更新日志.md | `release-2.md` |
| **3.3.7（含 3.3.7.1–3.3.7.6）** | ★ 本版本部署产物整理完善（A SQL 重组 主体 + 规则/执行流程/摘要/失败处置/下游协作） | `release-3.md` |
| **3.3.7.7 / 3.3.7.8** | ★ B 部分 部署目录完善 + C 部分 跨版本工具目录整理 | `release-4.md` |
| **3.3.7.9** | ★ D 部分 双轨部署基线产出（约定 37 全量轨 + 增量轨校准 + 机器门；`--no-tag` 跳过，可 `--rebuild-baseline` 补跑） | `release-4.md` |
| **3.3.8** | ★ 生成版本测试报告（取终态验收 build，保留实测/单测联合事实，单文件 HTML） | `release-4b.md` |
| **3.3.9** | ★ 整理 docs/references（对外需求归档 + 已满足标注） | `release-4.md` |
| **3.3.9.5** | ★ 收口**本版本**开发期变更台账（收口点 3；⛔ **必须先于 3.3.10**——台账内容此时尚未写回各族内容主文档，先合并主文档会让这批内容永久缺席）| `release-5.md` |
| **3.3.10** | ★ 版本规划文档整合（补充合并回主文档 + 清除废弃/延期需求） | `release-5.md` |
| **3.3.11** | ★ 全量详细设计生成（仅正式发布；**默认走变更范围增量**——只重算本次动过的专题、其余前滚，`--full-rebuild` 才全量重算） | `release-6.md` |
| **3.3.12bis** | ★ 零残留断言发布总闸（打 tag 前，⛔ 不接受任何 `skipped`；约定 33） | `release-6.md` |
| **3.3.13** | ★ 代码内版本标识对齐检查（打 tag 前最后一道；Important 级不硬阻断，无人值守 WARN + 自动登记欠账） | `release-6.md` |
| **3.4** | 打 Git 标签 + 创建版本分支并自动提交推送（3.4.1 提交 / 3.4.2 打 tag / 3.4.3 推送 / 3.4.4 失败处置） | `release-7.md` |
| **3.5 / 3.5bis / 3.6** | 更新项目记忆文件 / ★ baseline 历史版本归档（打完 tag 即搬，主文件留墓碑）/ 输出发布报告（含顶部欠账块） | `release-7b.md` |

> 收口：Step 3.6 完成 → 发布结束。**执行前务必已按 Step 进度 Read 对应 `release-N.md` 并逐项完成。**

---

## 情况 C：版本已发布

> ★ **与「版本落点决策门」的关系（交叉引用）**：re-release 是**版本已发布后又来新增量时的一条合法落点**——但**默认不该走它**。用户带新需求/bug 停在已发布版本时，入口 `/sprint-dev` Phase 0B.0 / `/sprint-bugfix` Phase 0C.0「版本落点决策门」会让用户三选一（落回 re-release / 新开 patch / 新开 minor），**re-release 仅在用户显式选择时才走本情况 C**。⚠️ **tag 移动风险**：本情况 C 会**强制移动已推送的 tag `v{x}` + 强制重建版本分支 + 强制推送**；**若该 tag 已被他人拉取 / 被 CI / 制品库消费，强制移动有实际风险**——正因如此它不能由执行体默认裁量、必须经用户在决策门显式选定（无人值守保守默认走"新开 patch、不动 tag"、绝不自动 re-release）。

**版本已处于「✅ 已发布」状态时再次执行 `/version {version}` = 重新发布（re-release）**（不是错误）：⛔ **入口即过改写授权门**（白名单第 4 处；与 Step 3.4.2.2 同一门，按最早触达点问一次，结果经 baseline `release_force_authorized` 传到 3.4.2）——**交互式**二选一（①授权重新发布 ②中止改用新补丁号）；**无人值守拒绝重新发布、直接退出**，不重写任何已发布文档。获授权后置 `REPUBLISH=1` 走版本发布流程（B-3）——自动关闭所有未关闭 Sprint（Step 3.1）、重跑发布产物、重打 tag + 重建版本分支指向本次新发布提交（Step 3.4.2 REPUBLISH 分支）+ 推送。除该门外全程不弹窗，仅终端 WARN：

```
♻️ 版本 {version} 已发布，本次为【重新发布】：将强制重打 tag v{x} + 重建版本分支 V{x} 指向本次新提交并强制推送。
```

> 只想补充设计/文档而非重新发布 → 另开补丁版本号 `/version V?.?.?`（里程碑名可省略由 Step 2.1.5 自动派生，或显式 `/version V?.?.? "M? hotfix"`）。

## 关键产物速查

| 产物 / 行为 | 权威 Step |
|------------|----------|
| 规划/发布模式自动判定 | [Step 1](#step-1判断执行模式) |
| 版本历史表（`memory/{version}/{user}/progress.md`，跨用户以最早规划者为权威） | [Step 2.5](../flows/version/planning-8.md) / [Step 3.3](../flows/version/release-2.md) |
| 代码内本应用版本号（`pom.xml` / `package.json` / `build.gradle` / `Cargo.toml` / `pyproject.toml` / `Dockerfile`）随版本号同步 | **规划期改齐** [Step 2.7.3](../flows/version/planning-8.md) → **发布期复核兜底** [Step 3.3.13](../flows/version/release-6.md)（同一实现 `{{AIDP_HOME}}/scripts/check_version_identifier.py`）|
| 未关闭 Sprint 自动 `/sprint-close` | [Step 3.1](../flows/version/release-1.md) |
| 版本更新日志.md（版本概览表 + 详情区块，倒叙置顶） | [Step 3.3.5](../flows/version/release-2.md) |
| 打 tag + 自动 commit/push | [Step 3.4](../flows/version/release-7.md) |
