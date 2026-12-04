# sprint-autopilot · Phase 3 详情分片 [8/15]（3.3 终审 + 3.4 收尾 Step 1–3 关闭方判定与发报告）

> **第 8/15 片**：3.3 终审 + 3.4 收尾 Step 1–3（定稿/报告/#3通知）。按命令主体 Phase 3 骨架表依次 Read，不省略子步骤与硬门；理据见同目录 `rationale.md`。

---

### 3.3 终审（无单独通知，并入 3.4）

0. **先判本任务终审授权，再读取审计输入或委派**。Phase 3.3 与 skeleton/final 共用 `autopilot-ceremony-gate.py audit-policy`：只读核对当前 version/build、持久 autopilot 根及父链；兼容既有根指针，不创建新任务、不补 grant。`ENTRY_MODE`、`req_scale` 缺失、手写跳过布尔值都不是授权依据。

   ```bash
   eval "$(python3 {{AIDP_HOME}}/scripts/autopilot_tick_flags.py --command autopilot --shell)"
   AUDIT_POLICY=$(python3 {{AIDP_HOME}}/scripts/autopilot-ceremony-gate.py audit-policy \
     --version "${TARGET_VERSION:?}" --build "${BUILD:?}") || { printf '%s\n' "$AUDIT_POLICY"; exit 1; }
   AUDIT_STATUS=$(printf '%s' "$AUDIT_POLICY" | python3 {{AIDP_HOME}}/scripts/aidp_json.py get status) || exit 1
   case "$AUDIT_STATUS" in
     NOT_REQUESTED)
       printf '%s\n' 'docs-audit: NOT_REQUESTED，本任务未授权终审，直接进入 Phase 3.4'
       ;;
     REQUIRED)
       AUDIT_EXECUTION_CONTEXT=$(printf '%s' "$AUDIT_POLICY" | python3 {{AIDP_HOME}}/scripts/aidp_json.py get execution_context) || exit 1
       AUDIT_SCALE=$(python3 {{AIDP_HOME}}/scripts/baseline_edit.py --version "$TARGET_VERSION" get req_scale.tier --default '') || exit 1
       case "$AUDIT_SCALE" in
         S|M|L) ;;
         *)
           python3 {{AIDP_HOME}}/scripts/autopilot_fail_handle.py --version "$TARGET_VERSION" \
             --phase 3.3-audit --reason audit-critical \
             --why 'missing-scale：终审缺少有效 req_scale.tier，未核验'
           exit 1 ;;
       esac
       ;;
     *) printf '%s\n' 'docs-audit: UNVERIFIED，禁止派发或继续成功出口'; exit 1 ;;
   esac
   ```

   `NOT_REQUESTED` 跳过下方 1–2，进入 3.4；不启动 auditor、不读/补 `req_scale`、不制造审计报告、不因本项累计失败/冻结，也不把未请求写成审计通过。上下文缺失、损坏、过期父链或任务/version/build 不符为 `UNVERIFIED` 并非豁免，先修复身份交接，不得以 `NOT_REQUESTED` 继续。实际 caller 另有 child 上下文时给 `audit-policy` / `check` 传 `--execution-context`；受限测试 child 不持有 docs-audit 不会抹掉父编排根的终审义务。

1. **仅 `REQUIRED` 时**启动 `version-auditor` Agent（独立子 Agent，审计八项 A–H），传入上一步验证的 `AUDIT_EXECUTION_CONTEXT`，按该根授权/共享预算派发。此时终审为强制仪式，任何入口模式（含交互式 / test-only）都不得自行删减（`--skip-audit` 仅 `/version` 内部开关，不豁免已授权的本终审）。Phase 3.4 的 gate 每次重新验授权，不接受手写跳过标记。

   > 上方围栏只读持久 `versions.{V}.req_scale.tier`，仅 S/M/L 合法，不按改动量重判、不默认 L；缺档位已按 `audit-critical` 阻断，不询问、不写成功出口。委派显式传 `trigger=autopilot`、`scale=<读回的档位>`、`build={BUILD}`、`output_path=docs/audit/{V}/version-output-audit-{BUILD}.md`，报告头注明「autopilot Phase 3.3 终审 · build={BUILD}」。gate 只认该 build 精确文件；即使 `PLANNING_DONE=1`，也不得以 `/version` 日期报告或其它 build 文件顶替。
2. 任一审计 Critical 或输入事实未核验（`overall=block`）→ 走「失败处置」流程（⛔ 散文不算处置，必须**可执行地**跑）：

  ```bash
  eval "$(python3 {{AIDP_HOME}}/scripts/autopilot_tick_flags.py --command autopilot --shell)"
  python3 {{AIDP_HOME}}/scripts/autopilot_fail_handle.py --version "${TARGET_VERSION:?}" \
    --phase 3.3-audit --reason audit-critical \
    --why "Phase 3.3 version-auditor 终审检出 Critical"
  # 退出码：0=已记账让位本 tick／3=已冻结（达阈或无唤醒源）／2=入参错（⛔ 此时什么都没写）
  ```

3. 已授权终审全部通过，或授权判定明确 `NOT_REQUESTED` → 进 Phase 3.4；后者报告步骤 `actualStatus: "skip"`、`output: "docs-audit: NOT_REQUESTED"` 区分未请求与通过。

### 3.4 完成通知 + 收尾

1. **补全本 build 执行结果骨架**：dev/部署步骤填实际，`testSummary` 待测；结论定稿、交付登记与 #3 按 **1.6 R-4 分流**执行。唯一报告形态为离线 HTML：`data/${BUILD}.js` 同源注册到结果 `index.html` 和计划 `plan.html`，禁止 markdown 报告。

   **1.1 补全执行数据**：按 `{{AIDP_HOME}}/templates/reports/AI执行报告/data/示例_build1001.js` 契约，将完整结果态序列化到 `docs/reports/$V/AI执行报告/.build-input-${BUILD}.json`（不放 memory 根、不手改产物），调用 `python3 {{AIDP_HOME}}/scripts/emit-report.py --kind exec --version "$V" --build "$BUILD" --data "docs/reports/$V/AI执行报告/.build-input-${BUILD}.json" --record-baseline 0`。骨架不写 `report_deliveries`，交付登记留 R-4；脚本用完自动删输入。
   - `links` 相对 `AI执行报告/index.html`；不写 `testReport` / `reportLink` 兄弟路径（由 app.js/plan.js 运行时推导），无 `planDoc`，计划链接为 `plan.html#/build/${BUILD}`。
   - `overview` 按模板完整填实际概览；`steps[]` 含 0/1/2 步，填 `actualStatus`（done/doing/fail/pend/skip）、实际 `duration` 与 `output`；`features[]` **逐功能点**刷新 done/doing/fail/skip，不仅按 Sprint 汇总。
   - 将有浏览器测试时 `testSummary` 占位 `{total:0,pass:0,fail:0,passRate:null,coverage:null,pendingBrowserTest:true}`，`overview.testPassRate=null`；真实结论由关闭方回填。保留 `defects`、`incidents`；`risks:[{id,level:"高|中|低",title,what,risk,advice}]` 必须为数组、不按 high/medium/low 分组；`todos:[{title,detail}]` 必须为对象数组，不用裸字符串。

   **1.2 确保已注册到两页**：`data/${BUILD}.js` 应已在 Phase 3.1.5 注册到 `index.html`（`assets/app.js` 之前）与 `plan.html`（`assets/plan.js` 之前）；任一页缺注册行则补追加（`src` 仍是 `data/${BUILD}.js`）。同一 build 重跑**覆盖** data 文件、不重复注册。

   **1.3 确认 steps/features 已刷新为实际态**：本步只需把 1.1 的 `steps[].actualStatus` / `features[].status` 对照实际结果刷新到这一份 data——plan.html 读 `plannedStatus` 看计划态、index.html 读 `actualStatus`/`status` 看实际态，**同源无双写**。未在 `code/` 落地的功能点 `status` 标 `fail`（严禁"列了即完成"）。

   **1.4 回写 baseline**：`versions.{V}.current_build` 对应的 `builds[]` 条目 `status: "dev_done"` + `finished_at`（测试结果待 aiauto-test 回填）。★ **同时标 `frontend_changed`（部署覆盖度信号）**：按本 build 保存的起始 commit 检查 `code/frontend/**`，缺失/损坏基线或 diff 失败时保守置 true 并记录原因，不解释成无改动；`true` 且 Step D 情形③前端探针已过则同置 `frontend_deploy_verified: true`。二者供 `autopilot-ceremony-gate.py` 3e「部署覆盖度」校验半截部署（前端有改动却无前端部署证据 → FAIL）。

   ⛔ **必须是可执行语句**——3e 是 `if/elif` 无 `else`：字段不是 `True` 时该门**连一行都不输出**，
   于是"前端改了却没部署"这类半截部署静默通过。散文声明不算写入：

   ```bash
   eval "$(python3 {{AIDP_HOME}}/scripts/autopilot_tick_flags.py --command autopilot --shell)"
   BEB="python3 {{AIDP_HOME}}/scripts/baseline_edit.py --version ${TARGET_VERSION:?} --build ${BUILD:?}"
   # 起始 commit 取 builds[].push_base_ref；不得凭 HEAD~1 推断本 build 前端改动。
   BUILD_BASE_COMMIT=$($BEB get push_base_ref --default "") || exit "$?"
   VCS_MODE=$(python3 {{AIDP_HOME}}/scripts/vcs.py mode) || exit 1
   if [ "${ENTRY_MODE:-}" = test-only ]; then
     # 本 build 没有开发改动；既有部署由测试入口核验，不借用其它 build 的 Git 差异。
     FE_CHANGED=false
   elif [ "$VCS_MODE" = none ]; then
     # X.0.0 的逐文件哈希清单含新增/修改/删除；缺证据时保守置 true，让 3e 要求部署覆盖度复核。
     CHANGES_ROOT="memory/${TARGET_VERSION}"
     FE_CHANGED=$(CHANGES_ROOT="$CHANGES_ROOT" python3 -c 'import json,os; from pathlib import Path; paths=list(Path(os.environ["CHANGES_ROOT"]).glob("*/sprints/sprint-*-local-changes.json")); print("true" if not paths or any(x["path"].startswith("code/frontend/") for p in paths for x in json.loads(p.read_text(encoding="utf-8"))) else "false")') || exit 1
   else
     FE_CHANGED=true
     if [ -n "$BUILD_BASE_COMMIT" ] && FE_PATHS=$(git diff --name-only --no-renames "$BUILD_BASE_COMMIT"..HEAD -- code/frontend/); then
       [ -n "$FE_PATHS" ] || FE_CHANGED=false
     else
       printf '%s\n' '⚠️ 前端改动证据未核验：基线缺失/无效或 diff 失败，保守要求部署覆盖度复核' >&2
     fi
   fi
   $BEB set status dev_done finished_at @now frontend_changed "$FE_CHANGED"
   ```

   **1.5 ★ 产物硬核自检**：index.html + plan.html + data/${BUILD}.js 都必须在且 data 已注册到两页：
     ```bash
     eval "$(python3 {{AIDP_HOME}}/scripts/autopilot_tick_flags.py --shell)"
     RPT="docs/reports/${TARGET_VERSION}/AI执行报告"   # ⛔ 花括号占位符不是 shell 变量：写成 {TARGET_VERSION} 会让下面三项硬核自检恒不命中、每轮刷假红
     { [ -f "$RPT/index.html" ] && [ -f "$RPT/plan.html" ]; } || echo "❌ 缺 AI执行报告 页面（回 Phase 3.4 step2 对账：cp 模板 index.html+plan.html+assets）"
     { [ -f "$RPT/data/${BUILD}.js" ] && grep -q "data/${BUILD}.js" "$RPT/index.html" && grep -q "data/${BUILD}.js" "$RPT/plan.html"; } \
        || echo "❌ 执行数据缺失/未注册到两页（回本步：写 data/${BUILD}.js → 注册 script 到 index.html + plan.html）"
     STRAY=$(ls "$RPT"/*_AI执行结果.md "$RPT"/AI执行计划_Build*.md 2>/dev/null); [ -n "$STRAY" ] && { echo "❌ 检出违规 markdown 报告（应只产 HTML）：$STRAY"; rm -f $STRAY; }
     ```
     任一缺失 → **必须就地补建**，不得跳过 AI 执行报告骨架直接进后续。

   **委派前置**：本轮若交接版本测试，先 Read 并执行 `flows/sprint-aiauto-test/phase-0-6b.md`「当前版本测试真实委派」围栏，冻结完整验收 manifest 并写入 child；缺清单/真实父链即阻塞，不委派、不标版本通过。

   **1.6 ★ 关闭方判定 + R-4 分流（「产出骨架」与「finalize + 发送」解耦的核心）**：
   ```bash
   # 从 baseline 读回 DEPLOY_MODE/SKIP_DEPLOY；不得用跨 Bash 调用的裸变量决定关闭方。
   eval "$(python3 {{AIDP_HOME}}/scripts/autopilot_tick_flags.py --shell)"
   # 将有浏览器测试 = 有本 build 就绪的部署（test-only 可复用已核实的部署）；mode 字段本身不是就绪证据。
   # 用户显式 --skip-aiauto-test 或 --skip-deploy 时不得交接浏览器测试。
   VCS_MODE=$(python3 {{AIDP_HOME}}/scripts/vcs.py mode) || exit 1
   BE="python3 {{AIDP_HOME}}/scripts/baseline_edit.py"
   DEPLOYED_AT=$($BE --version "$TARGET_VERSION" get last_deployed_at --default "")
   HANDOFF_AT=$($BE --version "$TARGET_VERSION" get phase_beta_done_at --default "")
   BUILD_STARTED=$($BE --version "$TARGET_VERSION" --build "$BUILD" get started_at --default "")
   DEPLOY_READY=0
   # test-only 可复用已有可测部署；开发路径必须看到本 build 开始后真实就绪的部署证据。
   # vcs_mode=none + cloud 即便遗留旧 last_deployed_at 也不具备本轮部署能力。
   if { [ "$VCS_MODE" = git ] || [ "${DEPLOY_MODE:-none}" = local ]; } \
      && [ -n "$DEPLOYED_AT" ] && [ -n "$HANDOFF_AT" ]; then
     if [ "${ENTRY_MODE:-}" = test-only ]; then
       DEPLOY_READY=1
     elif [ -n "$BUILD_STARTED" ] && [ "$($BE epoch "$DEPLOYED_AT" || echo 0)" -ge "$($BE epoch "$BUILD_STARTED" || echo 1)" ]; then
       DEPLOY_READY=1
     fi
   fi
   WILL_BROWSER_TEST=$( { [ "${SKIP_AIAUTO_TEST:-0}" != 1 ] && [ "${SKIP_DEPLOY:-0}" != 1 ] && { [ "${ENTRY_MODE:-}" = test-only ] || [ "${DEPLOY_MODE:-none}" != none ]; } && [ "$DEPLOY_READY" = 1 ]; } && echo 1 || echo 0 )
   [ "$DEPLOY_READY" = 0 ] && echo "⚠️ 无可验证部署（vcs_mode=$VCS_MODE，mode=${DEPLOY_MODE:-none}）：浏览器测试不交接旧服务，报告如实标记未执行"
   # ★ 落盘供下游收尾门（phase-3-9.md）读回 —— 它据此定 GATE_STAGE 与期望通知集
   python3 {{AIDP_HOME}}/scripts/autopilot_tick_flags.py set --command autopilot WILL_BROWSER_TEST "$WILL_BROWSER_TEST"
   # 同时落版本级真源，供从 3.4-finish 游标恢复时回读。
   python3 {{AIDP_HOME}}/scripts/baseline_edit.py --version "$TARGET_VERSION" \
     set will_browser_test "$WILL_BROWSER_TEST"
   ```
   - **`WILL_BROWSER_TEST=1`（将有浏览器测试 → 本 build 由测试链路关闭）**：**跳过下面 Step 2/3**。打印「✅ AI执行报告骨架就绪；testSummary + 报告交付登记 + #3 通知 = R-4 收尾，由 `/sprint-aiauto-test` 在 #F 之后 finalize/发送（见其 Phase 3.7），autopilot 不在此发」。直接进 Step 4 完成核验门（只校骨架）。开发链路的 dev-done 里程碑由 **#1d 部署通知**承担（不是 #3）。
   - **`WILL_BROWSER_TEST=0`（纯静态 / `--skip-deploy`，无浏览器测试 → autopilot 即 build 关闭方）**：autopilot **就地执行 R-4**——先 finalize `data/${BUILD}.js` 的 `testSummary` 为**静态自测结论**（⛔ **形状按【维度】不按【用例】**：CVL 产出是四态维度汇总 + 问题清单，无「用例数 / 通过率」概念，写成用例形状只能编数字。落 `unit:"dimension"`、`total`=适用维度数（Pass+Fail+未核验，不适用不计）、`pass`/`fail`/`unverified`/`not_applicable`=各态计数、`passRate`=`pass`/`total`（未核验不计通过）、`coverage:null`、`browserTested:false`；`unverified>0` 时 `note` 带「存在未核验维度（N 项）」，⛔ 不写「全部通过」；维度数取不到则 `total:null` + `note:"静态验收无用例计数"`）+ 刷 `overview.testPassRate` + data steps「AI 测试」步 `actualStatus: "skip"`（纯静态无浏览器测试），**再**跑下面 Step 2（定稿报告 + 交付登记）+ Step 3（发 #3，结论=静态自测、无浏览器测试）。

2. **★【R-4 收尾·仅 `WILL_BROWSER_TEST=0` 时由 autopilot 执行】定稿报告 + 交付登记 = 调 `emit-report.py`（不手工拷贝/改文件；**必须经它以写 `report_deliveries` 交付台账，否则收尾钢门交付检查会误判缺失**）**：先把含**真实静态 testSummary** 的完整执行数据序列化到本报告目录下的 `docs/reports/$TARGET_VERSION/AI执行报告/.build-input-${BUILD}.json`（不放 `memory/` 根），再调（**这次不带 `--record-baseline 0`**，让它回写交付台账；emit-report 用完自动删该输入）：
   ```bash
   eval "$(python3 {{AIDP_HOME}}/scripts/autopilot_tick_flags.py --shell)"; mkdir -p memory/.aidp
   python3 {{AIDP_HOME}}/scripts/emit-report.py --kind exec --version "$TARGET_VERSION" --build "$BUILD" \
     --data "docs/reports/$TARGET_VERSION/AI执行报告/.build-input-${BUILD}.json" \
     --baseline memory/.sprint-autopilot-baseline.json --json > memory/.aidp/emit-exec-${BUILD}.json
   # 脚本自动：写 data 结果态 + 注册两页（报告落本地 docs/reports/）→ 回写 baseline report_deliveries.exec_report
   AI_REPORT_URL=$(jq -r '.access_url // .report_path' memory/.aidp/emit-exec-${BUILD}.json)   # 报告仓库内相对路径
   ```
   - 本地/上传/通知独立记账；保留下游已授权上传扩展，结果经 `delivery-repair` 登记。#3 的 `--report-kind exec` 自动选 URL/仓库路径并说明权限及上传失败原因。完整 shell 与准确措辞见 `{{AIDP_HOME}}/templates/reports/README.md`「只补交付」；补交付不重测、不改 finalized 事实、不 force-amend、不 ZIP/附件外发。
   - **`WILL_BROWSER_TEST=1` 时本步整段跳过**（exec 报告的定稿 + 交付台账由测试链路在 #F 后经同一 `emit-report.py --kind exec` 执行，见 aiauto-test Phase 3.7）。

2bis. **★【R-4 收尾·必做】经统一定稿入口标为「报告已定稿」（终态 `closed`）**：

   ```bash
   eval "$(python3 {{AIDP_HOME}}/scripts/autopilot_tick_flags.py --shell)"
   PR=$(grep -oE '"passRate"[[:space:]]*:[[:space:]]*[0-9.]+' "docs/reports/${TARGET_VERSION:?}/AI执行报告/data/${BUILD:?}.js" 2>/dev/null | head -1 | grep -oE '[0-9.]+$')
   python3 {{AIDP_HOME}}/scripts/report_finalize.py --version "$TARGET_VERSION" --build "$BUILD" --kind exec \
     --pass-rate "${PR:-null}" --baseline memory/.sprint-autopilot-baseline.json
   ```

   ⛔ 不直接 `baseline_edit set ai_report_finalized`：冻结事实须先随报告落盘，否则报告可被覆盖。通过率未知写 `null`、不写 0。

3. **★【R-4 收尾·仅 `WILL_BROWSER_TEST=0` 时由 autopilot 执行】里程碑通知 #3（AI 执行报告里程碑，绿色 header；完整模板见 0.1bis「#3 AI执行报告通知完整模板」）**——经 `python3 {{AIDP_HOME}}/scripts/notify.py --node '#3' --auto --version "$V" --build "$BUILD" --report-kind exec …` 发出——⛔ 不要手工拼发送命令：渠道选择与台账登记已收编进 `--auto`（按 `notify.channels` 依次尝试，见 0.1bis）。退出码 3（未配置任何渠道）= 静默跳过本节点、不算失败。通知正文按该模板填充：执行情况 / 需求功能执行清单 / **测试结论（纯静态：「静态自测、无浏览器测试」+ code-verification-loop 通过率）** / 缺陷统计 / 风险建议 / 下一步导航；「查看完整报告」= `$AI_REPORT_URL`（报告相对路径 / 静态托管链接，直达本次 build 结果页）。**`WILL_BROWSER_TEST=1` 时本步整段跳过** —— #3 改由测试链路在 **#F 之后**发出、且携带**真实浏览器测试结论**（见 aiauto-test Phase 3.7）。

---

## ⛳ 本 Phase 出口：`run_state` 写盘（**硬动作，不可跳过**）

> 按 `invariants.md`「阶段推进不变式」，本片实质动作完成后、离开前立即写游标；未授权终审只记 `NOT_REQUESTED`，不清审计失败记录、不冒充审计完成。

```bash
eval "$(python3 {{AIDP_HOME}}/scripts/autopilot_tick_flags.py --shell)"
BE="python3 {{AIDP_HOME}}/scripts/baseline_edit.py"; V="${TARGET_VERSION}"
# ⛔ 进 3.4 收尾之前先自问 IRON-10：本轮测出的缺陷是否已走完「修复→重部署→铸新 build→复测」。
#    交互式单次（HAS_WAKE_SOURCE=0）同样由本次调用在本轮内跑完——0.3.4bis 那个触发点是 /loop
#    语境、本轮早已跑过，"没有下一 tick" 不是把缺陷连同处置决定交还用户的理由。
#    结构级兜底 = 收尾门 3m（报告 defects[] 有"待复验"却无后继 build 也未冻结 = FAIL）。
AUDIT_POLICY=$(python3 {{AIDP_HOME}}/scripts/autopilot-ceremony-gate.py audit-policy \
  --version "$V" --build "${BUILD:?}") || { printf '%s\n' "$AUDIT_POLICY"; exit 1; }
AUDIT_STATUS=$(printf '%s' "$AUDIT_POLICY" | python3 {{AIDP_HOME}}/scripts/aidp_json.py get status) || exit 1
case "$AUDIT_STATUS" in
  REQUIRED)
    python3 {{AIDP_HOME}}/scripts/autopilot_fail_handle.py --success --version "$V" --phase 3.3-audit || exit 1
    AUDIT_SUMMARY='Phase 3.3 终审完成' ;;
  NOT_REQUESTED) AUDIT_SUMMARY='Phase 3.3 docs-audit: NOT_REQUESTED' ;;
  *) exit 1 ;;
esac
$BE --version "$V" run-state "3.3-audit" "3.4-finish" "done" \
  --summary "$AUDIT_SUMMARY + Phase 3.4 完成通知已发" --pending ""
```

