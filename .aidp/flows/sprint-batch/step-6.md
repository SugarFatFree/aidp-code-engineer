# sprint-batch · Step 6 详情（浏览器仿真测试链路 6.0–6.6）

> 本文件是 `/sprint-batch` 命令 **Step 6**（编排 `/sprint-aiauto-test` 的浏览器仿真测试链路）的完整详细步骤，由命令主体在**进入 Step 6 时用 Read 工具按需加载**。命令主体只保留硬门 + 6.0–6.6 骨架表 + 指向本文件的指针。
>
> ⚠️ **权威性**：进入 Step 6 后，**以本文件为准逐项执行**，不得凭命令主体骨架或记忆略过任一子步骤（6.0 跳过判定 / 6.0.5 SQL 已应用校验 / 6.0.6 部署流程文档校验 / 6.1 用例存在性 / 6.2 deployment 配置 / 6.3 部署完成确认 / 6.4 baseline 预写 + 调 aiauto-test / 6.5 问题回写 / 6.6 兜底）。
> ⚠️ **维护**：本文件与命令主体同属 template 自有、随脚手架下发；改动后同步 bundle 副本 `assets/aidp/flows/sprint-batch/step-6.md`。理据/根因见同目录 `rationale.md`。

---

### Step 6：浏览器仿真测试链路（★ 编排 `/sprint-aiauto-test`）

> ⛔ **本步骤是 sprint-batch 与 sprint-aiauto-test 的衔接桥**。Step 1~5 跑的是"代码开发 + 单元/集成验证"，Step 6 跑的是"部署到运行环境后的真人视角浏览器仿真测试"，端到端闭环。（余下理据见同目录 `rationale.md`）

#### Step 6.0 跳过条件判定（按优先级）

> ⛔ **6.0.5 / 6.0.6 是【部署前】安全网，不受本跳过判定管辖——先跑它们，再做下表判定**。
> 它们校的是「SQL 有没有真的应用到库」与「现有部署操作前提是否齐备」，与"跑不跑浏览器测试"无关；
> 放在判定之后会被 `--skip-aiauto-test` 连坐，而 7×24 主路径恒带该 flag（根因见
> `{{AIDP_HOME}}/flows/sprint-autopilot/rationale.md`「部署前安全网为何要在 autopilot 侧再跑一次」）。

| 条件 | 行为 |
|------|------|
| 命令带 `--skip-aiauto-test` | 跳到「最终汇总报告」（6.0.5/6.0.6 已在本判定之前执行完），报告里标 `⏭️ 已跳过浏览器测试（用户显式 --skip-aiauto-test）` |
| Step 3 循环出现**硬失败**导致中断（编译/构建失败 / 设计文档缺失）| 直接跳过，报告里标 `⏭️ 已跳过（Step 3 硬失败，无可测产物）` |
| PRD 头部 `autopilot_decisions.deployment.mode == none` | 直接跳过，报告里标 `⏭️ 已跳过（该版本 deployment.mode=none）` |
| 上述全不命中 | 进 6.1 |

实际部署触发前只消费当前任务已经授权且仍适用的验证证据；仅 commit/push/deploy 请求不隐含补跑测试、CVL、全回归或迁移演练。未请求测试保留 NOT_REQUESTED，不形成部署欠账；跳过浏览器测试不免除部署授权。

#### Step 6.0.5 ★ SQL 已应用校验（部署前安全网 — 防「部署后表缺失报错」，约定 6）

> 本版本详细设计若含数据库，SQL 落 `docs/deployment/{version}/sql/增量/`，由 `/sprint-dev` 后端 Phase 1.2 Step 1 **开发期自动应用到开发库**（检测驱动、幂等，约定 6）。本步是**部署/测试前的兜底核验**——堵住边界（本版本有 SQL 但某些 Sprint 全前端未触发后端 Step 1、或开发期 DB 曾不可达导致未应用），避免未应用的 SQL 静默流到部署后才炸。

```bash
# 每个 Bash 调用从父任务取回版本；不借其它 tick 的 TARGET_VERSION 或全局当前版。
EXECUTION_CONTEXT="${EXECUTION_CONTEXT:?本次Bash显式传入父任务路径}"
CTX=$(python3 {{AIDP_HOME}}/scripts/entry_context.py route --execution-context "$EXECUTION_CONTEXT" --json) || exit $?
VERSION=$(printf '%s' "$CTX" | python3 {{AIDP_HOME}}/scripts/aidp_json.py get identity.version) || exit $?
[ -n "$VERSION" ] || { echo "⛔ 取不到版本号（TARGET_VERSION 与 current-version 均空）→ 中止本步，不静默跳过"; exit 1; }
_WHO=$(python3 {{AIDP_HOME}}/scripts/vcs.py user) || exit $?
SQL_CHECK=$(python3 {{AIDP_HOME}}/scripts/deployment_ops.py --root . sql-applied \
  --version "$VERSION" --user "$_WHO"); SQL_RC=$?
printf '%s\n' "$SQL_CHECK"
case "$SQL_RC" in
  0) ;; # 消费 status：verified 仅表示台账与当前 SQL 哈希一致；not-applicable 表示无须检查，均非真实库实查。
  1) echo 'WARN：SQL 缺已应用记录或内容已变；核对现有迁移方式，不自动补执行数据库操作。';;
  *) echo 'UNVERIFIED：SQL 台账输入/读取失败，不能报告已应用。'; exit "$SQL_RC";;
esac
```

#### Step 6.0.6 部署操作前提核对

读取版本规划/正式发布已有操作说明（版本根 README 或现有部署流程，只读不写），核对本次目标环境/服务/库、既有命令与 SQL 顺序。没有版本专属 Markdown 不等于无法部署；仅报告确实缺失的操作前提，不回调 `/sprint-dev` 补建文档，不触碰 `docs/deployment`。

备份与部署后核验不属于 AIDP 通用要求（项目自有运维策略），不额外要求。无 CI/pipeline 时沿既有轻量路径，不循环探测。部署请求不新增测试/CVL/全回归或迁移演练，正式 aiauto 测试/报告仍由原链路按已授权职责执行。

#### Step 6.1 测试用例存在性校验（测试人员或研发自测任一存在即可）

`/sprint-aiauto-test` Phase 2.0 用例来源优先级铁律：测试人员为主（`docs/testing/{version}/正式用例/`）+ 研发自测查漏补充（`docs/testing/{version}/研发自测/` 或单文件 `docs/testing/{version}/研发自测.md`）。本步骤只确保至少有一处有用例可读：

```bash
EXECUTION_CONTEXT="${EXECUTION_CONTEXT:?本次Bash显式传入父任务路径}"
CTX=$(python3 {{AIDP_HOME}}/scripts/entry_context.py route --execution-context "$EXECUTION_CONTEXT" --json) || exit $?
VERSION=$(printf '%s' "$CTX" | python3 {{AIDP_HOME}}/scripts/aidp_json.py get identity.version) || exit $?
V="docs/testing/$VERSION"

# 测试人员用例：正式用例/ 下排除环境配置 + 待澄清
TEST_TEAM_HAS=$(find "$V/正式用例" "$V/测试验收" "$V/测试执行" -maxdepth 1 -name "*.md" \
  -not -name "_*" \
  -not -name "00*" -not -name "01_测试环境与账号.md" -not -name "99_*" -not -name "README.md" 2>/dev/null | head -1)
# ⛔ 必须排除 `00*`（索引）：否则目录只剩 `00_索引.md` 时本步判「✅ 用例存在」放行，
#    而 aiauto-test 按其单一信源（sprint-aiauto-test/phase-2-1.md）判零用例 → 累计 env_fail_streak、
#    3 tick 后按 testplan-incomplete 冻结。排除口径以 sprint-aiauto-test/phase-2-1.md 为准。

# 研发自测用例：研发自测/ 子目录或单文件
DEV_HAS=$(find "$V/研发自测" -maxdepth 2 -name "*.md" -not -name "_*" -not -name "99_*" -not -name "01_测试环境与账号.md" -not -name "01_研发自测方案.md" -not -name "00_研发自测方案.md" -not -name "00_索引.md" -not -name "README.md" 2>/dev/null | head -1)
[ -z "$DEV_HAS" ] && [ -f "$V/研发自测.md" ] && DEV_HAS="$V/研发自测.md"

if [ -n "$TEST_TEAM_HAS" ] || [ -n "$DEV_HAS" ]; then
  echo "✅ 测试用例存在，进 Step 6.2"
  [ -n "$TEST_TEAM_HAS" ] && echo "   → 测试人员用例（正式用例/）：✓"
  [ -n "$DEV_HAS" ] && echo "   → 研发自测用例：✓"
else
  echo "⚠️ 正式用例/ 与 研发自测/ 均无用例，跳过 AI 自动化测试"
  # 报告里标 ⏭️ 已跳过（测试用例缺失，请先跑 /sprint-plan 或 /version 补生成）
  # 不主动调 /sprint-plan：用例缺失时保守跳过 AI 测试并记入报告，不自动补生成用例
  echo "⏭ 跳过 Step 6，直接进入最终汇总报告"
  exit 0   # ⛔ 必须真退出：此处曾写裸词 GOTO_FINAL_REPORT（不存在的命令），
           #    逐字执行 command not found 且其后无 exit，会带着未初始化状态继续往下跑
fi
```

#### Step 6.2 deployment 配置读取与确认

1. **沿用已确认配置来源**：PRD 与项目 fallback 的优先级、冲突检测统一由 `autopilot_decisions_merge.py` 处理，不取任意第一份 PRD、不用 awk 匹配其它章节的 mode。
2. **读取当前任务版本的 deployment**：
   ```bash
   EXECUTION_CONTEXT="${EXECUTION_CONTEXT:?本次Bash显式传入父任务路径}"
CTX=$(python3 {{AIDP_HOME}}/scripts/entry_context.py route --execution-context "$EXECUTION_CONTEXT" --json) || exit $?
   VERSION=$(printf '%s' "$CTX" | python3 {{AIDP_HOME}}/scripts/aidp_json.py get identity.version) || exit $?
   PRD_ROOT=$(python3 {{AIDP_HOME}}/scripts/baseline_edit.py get prd_root --default docs/requirements) || exit $?
   DEPLOYMENT=$(python3 {{AIDP_HOME}}/scripts/autopilot_decisions_merge.py --version "$VERSION" --prd-root "$PRD_ROOT" --get deployment) || exit $?
   [ -n "$DEPLOYMENT" ] || DEPLOYMENT='{}'
   DEPLOY_MODE=$(printf '%s' "$DEPLOYMENT" | python3 {{AIDP_HOME}}/scripts/aidp_json.py get mode --default '') || exit $?
   ```
3. **分支处理**：
   - **deployment 段完整**（含 mode + 对应 mode 的 URL/等待时长 + 登录段（如需要））→ 直接沿用；已有授权不再重复询问，`--auto-aiauto-test` 不扩大父授权。
   - **deployment 缺失或字段不全** → 主动用 `AskUserQuestion` **分批收集**（deployment 字段清单以 `/sprint-aiauto-test` Phase 0.3 为单一信源，不在此复述具体字段名），先查已有环境记录；仍缺才收集。document 已授权才写回 PRD 头部 `autopilot_decisions.deployment`，否则仅传当前执行上下文；仅在已获 commit 授权（约定 24 / 动作授权）时 `git add + commit`，否则只写回不提交；commit 消息 `feat({version}): 补充 deployment 配置（sprint-batch Step 6.2）`
   - **deployment.mode == none** → 由 6.0 判定门兜住，本步骤不会到这
   - **★ `--unattended` / `/loop` 无人值守（不弹窗铁律，勿只靠顶部 catch-all）**：deployment 段完整 → 直接"沿用"、不弹窗；字段不全 → 不弹窗收集，按已有字段跑、缺字段标 `{待用户填写}` 占位交测试链路（同 aiauto-test Phase 0.6 无人值守守卫口径），绝不因本步 `AskUserQuestion` 挂起。

> ★ **不调 sprint-aiauto-test 的 Phase 0.3 / sprint-autopilot 的 Phase 0.6**（按约定 21）：sprint-batch 自己用 `AskUserQuestion` 收集后写回 PRD，aiauto-test 跑时直接读取已写入的 deployment 段。

#### Step 6.3 部署就绪证据

读取同一目标/版本的实际部署回执，交 6.4 的 `/sprint-aiauto-test` 有界就绪探针核对本地或云端目标；不再询问“是否已经部署”。配置中的 URL、mode 仅用于定位，不是部署成功证据。目标未就绪或回执与目标不符，按测试入口记录具体阻塞和恢复方式，不测试旧服务。

缺少必要部署动作时仅在已有 deploy 授权内执行项目现有命令；本步骤不取得启动服务、构建、推送或数据库写权限。无人值守不等待人工回复；无唤醒源时不得以“下 tick 再看”结束未完成工作，有界重试后明确返回未完成。

#### Step 6.4 ~ 6.6

> 📄 **本段全文见 `step-6b.md`**（6.4 baseline 预写 + 调用 `/sprint-aiauto-test --once`、6.5 问题回写「问题汇总清单」、6.6 整体失败兜底）。进入本段第一动作 = Read 该文件。
