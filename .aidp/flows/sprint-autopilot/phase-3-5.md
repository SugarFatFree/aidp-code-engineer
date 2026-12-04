# sprint-autopilot · Phase 3 详情分片 [5/15]（3.2 批量 Sprint 执行 + 推送 + 出口游标）
<!-- flowvar-check: allow VKEY -->

> 本片覆盖 Phase 3.2：批量 Sprint、推送、部署与出口游标；进入本阶段后按本文逐项执行。
> 分片清单见 `{{AIDP_HOME}}/commands/sprint-autopilot.md`，维护理由见同目录 `rationale.md`。

---

### 3.2 批量 Sprint 执行（里程碑通知 #1c 开发开始 + #2 在循环内 + #1d 部署完成）

**正式身份传播**：本片仅消费当前版本的 formal `EXECUTION_CONTEXT`。普通增量也继承 formal；所有 dev/bugfix/batch 调用附原路径。逐 Sprint 派发使用下面 fork 的子路径，跨 tick 从既有派发状态取回，不按当前命令重新 resolve。

**实测意图下传**：本轮 `SKIP_AIAUTO_TEST!=1` 时，调用 `/sprint-batch`、逐 tick 的 `/sprint-full` 或增量 `/sprint-dev` 均附 `--aiauto-test-required`；本轮显式跳过实测则不附该 flag。批次局部 `--skip-aiauto-test` 只避免重复启动测试链路，不取消该生成义务。


> `ENTRY_MODE=incremental` 不跑全量 `/sprint-batch`，改经 `/sprint-bugfix` 或 `/sprint-dev` 落地增量改动；#1c/#1d、部署、子流程 R 与回写 build 仍照常执行。`full` 模式跑全量 Sprint。

0. **里程碑通知 #1c 开发开始（见 0.1bis；总是发）**——`/sprint-batch` 执行**前**经 `notify.py --auto` 发送（公共字段 + 下列内容）：
   ```
   🔨 {项目名称} {TARGET_VERSION} · 开发开始
   版本：{TARGET_VERSION}
   计划：{N} 个 Sprint，逐个 start → dev → test（静态）→ bugfix → close
   分支：{branch}
   部署模式：{local | cloud | none}（按 autopilot_decisions.deployment）
   进度：每个 Sprint 关闭时播报（#2 通知），全部完成发 #3 AI执行报告
   ```

> ★ 进入步骤 1 前从 baseline 读回本 tick 信号（shell state 不跨 Bash 调用），并将两值写入子 Agent prompt：
> `BE="python3 {{AIDP_HOME}}/scripts/baseline_edit.py"; HAS_WAKE_SOURCE=$($BE get autopilot.wake_source_this_tick --default 0); LOOP_UNATTENDED=$($BE get autopilot.loop_unattended_this_tick --default 0)`

1. **★ 执行粒度决策（#1 上下文优化 —— 决定"一 tick 跑几个 Sprint"，先于下面的调用）**：全量开发把 N 个 Sprint 的 dev/test/bugfix 往返**线性累积在同一上下文**，是 autopilot 单 tick 破 1M 上下文的最大来源。故按上下文分流：
   - **`HAS_WAKE_SOURCE=1`（`/loop` / cron）且未带 `--batch-one-tick`（★ 默认）= 逐 tick 单 Sprint**：进入下方 **1.1 单 Sprint 可执行分支**，本 tick 只跑下一个未关闭 Sprint。
   - **`HAS_WAKE_SOURCE=0`（交互式单次 / 裸 `--unattended`）或 `--batch-one-tick`**：走下面的 `/sprint-batch`，**本轮内连跑到全部 Sprint 关闭为止**。⛔⛔ **此时绝对禁止 `UNATTENDED_YIELD`**（无受托人 = 永久停摆）。上下文靠 #2 子 Agent 隔离压。
   - **`ENTRY_MODE=incremental`**：增量本身即一个改动单元、无多 Sprint 累积，不拆 tick，一 tick 跑完。

   **1.1 `HAS_WAKE_SOURCE=1` 默认逐 tick 单 Sprint（★ 必须实际执行，不得只更新游标）**：

   **① 计算下一个待跑 Sprint（fail-closed）**：
   ```bash
   # 先从权威计划与已关闭归档计算下一个 Sprint；任一集合为空都 fail-closed。
   eval "$(python3 {{AIDP_HOME}}/scripts/autopilot_tick_flags.py --shell)"
   BE="python3 {{AIDP_HOME}}/scripts/baseline_edit.py"; V="${TARGET_VERSION:?}"
   # ★ Sprint 集合唯一口径 = plan_sprints.py（根因见 rationale.md「计划文件的三种解析法」）
   _PS=$(python3 {{AIDP_HOME}}/scripts/plan_sprints.py --version "$V" --shell) || exit 1
   eval "$_PS"; : "${REMAIN_COUNT:?plan_sprints fail-closed}"
   # ⛔ 本 exit 0 **只结束本围栏、不让位本 tick**（全仓唯一例外，见 rationale「全部关闭分支的 exit 0」）
   [ "$REMAIN_COUNT" -eq 0 ] && { echo "✅ 全部 Sprint 已关闭 → 跳过 Sprint 循环 → Read phase-3-5b.md，从步骤 2.5『部署触发前置』（commit → 分类 → push）执行（不退本 tick）"; exit 0; }
   SPRINT_NO="$NEXT_SPRINT"; echo "SPRINT_NO=$SPRINT_NO"
   # ★ 派发前先记「进入」：tick 在 ② 里被硬超时杀掉时 ③ 一行都不会跑，不先写 run-state 则
   #   phase_enter_count 不涨、stuck 熔断永不触发 → 同一 Sprint 每个 tick_max 静默重跑一遍。
   $BE --version "$V" run-state "3.2-dev" "3.2-dev" "$SPRINT_NO" --enter \
     --summary "Sprint-$SPRINT_NO 已派发子 Agent 执行" || exit 1
   ```

   **② 委派子 Agent 执行该 Sprint（IRON-8）**：派发前重读 `check_open_sprints.py --version {TARGET_VERSION} --scope started --json`。`open=[]` 正常开工；`open` 恰为本轮编号时附 `--resume`（子命令恢复门仍须核对所属用户）；其他在途或读取错误直接按③失败记账，禁止先 close 清场。恢复不得改写已有 build，也不得绕过下一步的实物核验。
   Sprint子任务只取父授权与开发组合的交集；commit/push/deploy/live/full-regression留版本父级，避免close等待其后的交付。父预算仍共享：

   ```bash
   eval "$(python3 {{AIDP_HOME}}/scripts/autopilot_tick_flags.py --shell)"
   SPRINT_NO=$(python3 {{AIDP_HOME}}/scripts/baseline_edit.py --version "${TARGET_VERSION:?}" get run_state.next_sprint --default '') || exit $?
   : "${SPRINT_NO:?当前派发Sprint游标缺失}"
   EXECUTION_CONTEXT=$(python3 {{AIDP_HOME}}/scripts/baseline_edit.py --version "$TARGET_VERSION" get execution_context --default '') || exit $?
   SPRINT_ALLOW=$(python3 - "$EXECUTION_CONTEXT" <<'ACTIONS'
import json, sys
sys.path.insert(0, "{{AIDP_HOME}}/scripts")
from execution_policy import BASE_ACTIONS, COMMAND_ACTIONS
parent = json.load(open(sys.argv[1]))
development = BASE_ACTIONS | set(COMMAND_ACTIONS["sprint-full"])
print(*["--allow-action=" + a for a in sorted(development & set(parent["allowed_actions"]))])
ACTIONS
   ) || exit $?
   [ -n "$SPRINT_ALLOW" ] || { printf '%s\n' 'NOT_REQUESTED: 无Sprint开发动作'; exit 0; }
   SPRINT_POLICY_ARGS=(); read -ra SPRINT_POLICY_ARGS <<< "$SPRINT_ALLOW"
   SPRINT_CONTEXT_RESULT=$(python3 {{AIDP_HOME}}/scripts/entry_context.py fork --root . \
     --execution-context "${EXECUTION_CONTEXT:?当前版本formal上下文缺失}" --sprint "$SPRINT_NO" "${SPRINT_POLICY_ARGS[@]}" --json) || exit $?
   SPRINT_EXECUTION_CONTEXT=$(printf '%s' "$SPRINT_CONTEXT_RESULT" | python3 {{AIDP_HOME}}/scripts/aidp_json.py get execution_context) || exit $?
   ```

   用 `Agent({run_in_background:false})` 派子 Agent 跑
   `/sprint-full ${SPRINT_NO} --execution-context "$SPRINT_EXECUTION_CONTEXT" --unattended --from-batch [--resume] [--aiauto-test-required]`（正常 start→dev→test→bugfix→close；恢复跳过 start，从 dev 继续），
   要求它**只回传 compact JSON** `{"sprint":"NNN","closed":true|false,"reason":"..."}`。
   拿到回传后、进入下方判定围栏前，先把 `reason` 落盘，供失败分支把真因写进冻结卡与告警台账（否则只剩笼统「无 close 归档」，写集为空这类结构性真因被掩埋）：
   <!-- flowvar-check: allow TARGET_VERSION SPRINT_REASON 本围栏由命令端注入版本、子 Agent 回传 reason 代入 -->
   ```bash
   # SPRINT_REASON 取子 Agent 回传的 reason 原文（无则空串）；仅记录，不改判定。
   python3 {{AIDP_HOME}}/scripts/baseline_edit.py --version "${TARGET_VERSION:?}" \
     set dev_fail_reason "${SPRINT_REASON:-}" || exit $?
   ```
   ⛔ **斜杠命令不能写进 bash 围栏**（它不是 shell 命令，在 Bash 工具里必 `127`；见 rationale.md「斜杠命令进围栏」）。

   **③ 据落盘产物判定 + 记账 + 写游标**（⛔ 只认 close 归档文件，不信子 Agent 口述）：

   ```bash
   eval "$(python3 {{AIDP_HOME}}/scripts/autopilot_tick_flags.py --shell)"
   BE="python3 {{AIDP_HOME}}/scripts/baseline_edit.py"; V="${TARGET_VERSION:?}"
   _PS=$(python3 {{AIDP_HOME}}/scripts/plan_sprints.py --version "$V" --shell) || exit 1
   eval "$_PS"; : "${REMAIN_COUNT:?plan_sprints fail-closed}"
   read -ra CLOSED_AFTER <<< "$CLOSED_SPRINTS"
   SPRINT_NO=$($BE --version "$V" get run_state.next_sprint --default "")
   # ★ 游标丢失必须显式 fail：空数组 + 空模式会互相命中，最坏组合反被判成功（rationale.md）
   if [ -z "$SPRINT_NO" ]; then
     # ⛔ 不能只 bump 就 exit：无唤醒源（--once / 无 loop）时【没有下一 tick 可叠 streak】，
     #    这一条路径会停下来且不冻结、不发 #4、不写告警台账 —— 与「还在正常跑」完全同形。
     #    统一走 autopilot_fail_handle：记账 → 判阈（内含「无唤醒源即当场达阈」）→ 冻结四件套 → #4 + 本地告警。
     $BE --version "$V" set dev_fail_phase "3.2-dev"
     python3 {{AIDP_HOME}}/scripts/autopilot_fail_handle.py --version "$V" \
       --phase 3.2-dev --reason handoff-exhausted \
       --streak-key dev_fail_streak --threshold "${DEV_FAIL_FREEZE_THRESHOLD:-3}" \
       --why "run_state.next_sprint 为空（游标丢失），无法定位本轮该跑哪个 Sprint，结构性不可自愈"
     S=$($BE --version "$V" get dev_fail_streak --default 0)
     echo "⛔ run_state.next_sprint 为空（游标丢失，dev_fail_streak=$S）→ 让位本 tick"; exit 0
   fi
   # ⛔ 失败不能裸 exit 1（记账范式同 phase-3-9，根因见 rationale.md「裸退让熔断永不达阈」）
   if ! printf '%s\n' "${CLOSED_AFTER[@]}" | grep -qx "$SPRINT_NO"; then
     # ★★ 记账 → 判阈 → 冻结四件套 → #4 一次做完（含「无唤醒源即当场冻结」；根因见 rationale.md「3.2 的达阈冻结」）。
     #   ⛔ 不在这里内联 `$BE set` 冻结：三次写盘不查返回码 = 「通知说冻了、盘上没冻」。
     # 真因取自子 Agent 回传并落盘的 dev_fail_reason；为空则回退通用文案。写集为空等真因借此进冻结卡与告警。
     DEV_REASON=$($BE --version "$V" get dev_fail_reason --default "") || exit 1
     WHY="Sprint-$SPRINT_NO 未取得 close 归档（3.2-dev），结构性不可自愈，请人工介入"
     [ -z "$DEV_REASON" ] || WHY="Sprint-$SPRINT_NO 未取得 close 归档；子 Agent 回传：$DEV_REASON"
     FH=0; python3 {{AIDP_HOME}}/scripts/autopilot_fail_handle.py --version "$V" \
       --phase 3.2-dev --reason handoff-exhausted \
       --streak-key dev_fail_streak --threshold "${DEV_FAIL_FREEZE_THRESHOLD:-3}" \
       --title "开发受阻：Sprint 未取得 close 归档" \
       --why "$WHY" || FH=$?
     [ "$FH" = 2 ] && { echo "⛔ 失败处置入参/环境错（什么都没写）→ 修好后重跑本块"; exit 1; }
     S=$($BE --version "$V" get dev_fail_streak --default 0)
     $BE --version "$V" run-state "3.2-dev" "3.2-dev" "$SPRINT_NO" \
       --summary "Sprint-$SPRINT_NO 未取得 close 归档（第 $S 次）" --pending "sprint-close-failed"
     [ "$FH" = 3 ] && { echo "⛔ Sprint-$SPRINT_NO 无 close 归档（dev_fail_streak=$S）→ 已冻结本版止损"; exit 0; }
     echo "UNATTENDED_YIELD ⛔ Sprint-$SPRINT_NO 无 close 归档产物（dev_fail_streak=$S）→ 让位本 tick"; exit 0
   fi
   python3 {{AIDP_HOME}}/scripts/autopilot_fail_handle.py --success --version "$V" --phase 3.2-dev || exit 1
   # 本块开头那次 plan_sprints 扫描发生在子 Agent 收工【之后】，CLOSED/REMAIN 已是最新态
   REMAIN_AFTER="$NEXT_SPRINT"
   $BE --version "$V" run-state "3.2-dev" "3.2-dev" "${REMAIN_AFTER:-done}" \
     --summary "Sprint-$SPRINT_NO 已完成 start→dev→test→bugfix→close" --pending ""
   # ★ 让位前**可执行地**断言唤醒源（理据见 rationale.md「让位前必须断言唤醒源」）
   eval "$(python3 {{AIDP_HOME}}/scripts/autopilot_tick_flags.py --shell)"
   if [ -n "$REMAIN_AFTER" ] && [ "${HAS_WAKE_SOURCE:-0}" = "1" ]; then
     echo "UNATTENDED_YIELD"; exit 0   # 让位本 tick，下一 tick 接着跑 Sprint-$REMAIN_AFTER
   elif [ -n "$REMAIN_AFTER" ]; then
     echo "⛔ 无唤醒源（HAS_WAKE_SOURCE=0）⇒ 禁止让位：本轮内继续跑下一个 Sprint-$REMAIN_AFTER"
   fi
   ```

> ⬇️ **步骤 2–4（`/sprint-batch` 执行——每个 Sprint 走 `/sprint-start` → `/sprint-dev` → `/sprint-test` → `/sprint-bugfix` → `/sprint-close`——+ 推送 + 部署动作 + #2 通知 + `--single-sprint`）已外置到 `phase-3-5b.md`**
> （本片达 20KB 上限，按本目录二次切分约定拆）。**进入步骤 2 前必须 `Read` 它**；步骤 2–4 执行完后回到本片执行下方出口 `run_state` 写盘，
> ⛔ 二者都不是可选附录。


---

## ⛳ 本 Phase 出口：`run_state` 写盘（**硬动作，不可跳过**）

> 本 Phase 动作完成后立即写 `run_state`；`next_phase`/`next_sprint` 是续跑与收尾门的必要状态，不得省略。
>

⛔ **「算」与「写」必须在同一个 Bash 围栏内**：shell state 不跨 Bash 工具调用，拆成两块会让
`NEXT_PHASE_AFTER_DEV` / `NEXT_SPRINT` **恒空** → `run-state` 写进空游标 → 下 tick 断点续跑失效、
从 Phase 3.0 全量重推，Stop hook 的中间 yield 豁免同时失灵。下面就是完整的一整块（就地重算，
不依赖任何跨围栏变量），写盘前还有一道"算空即拒写"的兜底：

```bash
eval "$(python3 {{AIDP_HOME}}/scripts/autopilot_tick_flags.py --shell)"
BE="python3 {{AIDP_HOME}}/scripts/baseline_edit.py"; V="${TARGET_VERSION:?TARGET_VERSION 未由 tick flags 提供}"
# ★ 同上：Sprint 集合唯一口径 = plan_sprints.py（fail-closed 内建，含"计划在但解析不出 Sprint"）
_PS=$(python3 {{AIDP_HOME}}/scripts/plan_sprints.py --version "$V" --shell) || exit 1
eval "$_PS"; : "${REMAIN_COUNT:?plan_sprints fail-closed}"
REMAINING_SPRINTS="$REMAIN_COUNT"; NEXT_SPRINT_NO="$NEXT_SPRINT"
if [ -n "$NEXT_SPRINT_NO" ]; then
  NEXT_PHASE_AFTER_DEV="3.2-dev"; NEXT_SPRINT="$NEXT_SPRINT_NO"
else
  NEXT_SPRINT="done"
  # ⛔ 判据真源【不在 baseline】，走 tick_flags 读真源（见 rationale.md「3.2 出口路由」）
  eval "$(python3 {{AIDP_HOME}}/scripts/autopilot_tick_flags.py --shell)"
  CICD_BOUND="${CICD_PIPELINE_BOUND:-0}"   # ← memory/aidp-config.yaml cicd 段（provider + pipelines.<env>，同 cicd_watch.py 的真源）
  READY_CFG="${CLOUD_READY_URL:-}"         # ← PRD autopilot_decisions.deployment（按版本取）
  # 无 Git 的 cloud 不能 push，也不能进入 3.2.1-deploy/probe 游标等待不存在的远端部署。
  # VCS_MODE 从本围栏 tick flags 取回；未提供时以入口能力检测为准，不可把 none 默认成 git。
  VCS_MODE=$(python3 {{AIDP_HOME}}/scripts/vcs.py mode) || exit 1
  if [ "${VCS_MODE:-git}" = "git" ] && [ "${DEPLOY_MODE:-none}" = "cloud" ] && [ "${SKIP_DEPLOY:-0}" != "1" ] && [ "${CICD_BOUND:-0}" != "0" ]; then
    NEXT_PHASE_AFTER_DEV="3.2.1-deploy"
  elif [ "${VCS_MODE:-git}" = "git" ] && [ "${DEPLOY_MODE:-none}" = "cloud" ] && [ "${SKIP_DEPLOY:-0}" != "1" ] && [ -n "$READY_CFG" ]; then
    NEXT_PHASE_AFTER_DEV="3.2.1-probe"
  else
    NEXT_PHASE_AFTER_DEV="3.3-audit"
  fi
fi
[ -n "$NEXT_PHASE_AFTER_DEV" ] && [ -n "$NEXT_SPRINT" ] \
  || { echo "⛔ 出口游标算空，禁止写盘（写空游标 = 下 tick 从头重推）"; exit 1; }
$BE --version "$V" run-state "3.2-dev" "$NEXT_PHASE_AFTER_DEV" "$NEXT_SPRINT" \
  --summary "Phase 3.2：Sprint-${CURRENT_SPRINT:-无} 已关闭；剩余 ${REMAINING_SPRINTS} 个" --pending ""
```

> `next_sprint` 非 `done`（或 `next_phase` 为跨 tick 等待游标 `3.2.1-*`）即代表「中间 yield-tick」——Stop hook 据此豁免收尾门（`hooks/autopilot-stop-guard.py`；它只拦正在执行 autopilot tick 的轮次，测试链路与普通对话一律放行）。
