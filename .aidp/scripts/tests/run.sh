#!/usr/bin/env bash
# 一次跑**全部**确定性脚本回归单测。任一失败即非零退出（供 CI）。
#
# 用法（仓库根）：bash .aidp/scripts/tests/run.sh
#   RUN_JOBS=N  按 N 路并发执行套件（默认 1 = 原串行行为；需 Bash ≥ 4.3）。
#               各套件输出与汇总口径、退出码与串行一致，只是重叠执行。
#
# ★ 收录铁律：**全仓每一个** `tests/` 目录下的 test_*.py / test_*.js 都必须在此登记
#   —— 当前有两处：`.aidp/scripts/tests/` 与 `skills/aidp-code-engineer/scripts/tests/`。
#   ⛔ 别把"tests/"默读成只有前者：后者守的是脚手架 skill 自身（镜像器 / 脚手架库 / 记忆文件同步器），
#   漏收即它红了也没人知道。漏收 = 该套件永远绿不了也红不了（与"护栏无调用方"同类）。
#   新增测试文件时同步加一行；勿依赖通配自动发现（顺序与跳过条件需显式可读）。
#   `test_guard_scripts.py` 的「run.sh 收录全部 test_* 文件」用例会机器回检本清单。
set -u
here="$(cd "$(dirname "$0")" && pwd)"
# ⛔ 必须是**仓库根**（`.aidp/scripts/tests` 往上 3 级）：凡是按仓库根解析路径的断言都依赖 cwd。
#   cd 错一级 = 这个受祝福的入口恒红，真新增的破坏混在老红里看不出来（恒红 = 等于没有）。
root="$(cd "$here/../../.." && pwd)"
cd "$root"
# 不写字节码：部分用例会执行脚手架 bundle（assets/）里的脚本副本，落下 __pycache__ 即被 mirror --check 判为漂移
export PYTHONDONTWRITEBYTECODE=1

rc=0
suites=0
failed_suites=()
total_pass=0
total_fail=0
total_skip=0
lost_suites=()
# ⛔ 日志不放系统 /tmp：实测同机其它进程的启动清理会把 /tmp 下的文件删掉，
#   一旦日志中途蒸发，本套件的「N passed / M failed」行就抽不到 → 断言数**静默少算**
#   （判定不受影响：rc 取子进程退出码，与日志无关；但计数会缩水，正是本仓「分母注水」要防的形态）。
#   落到仓库内已 gitignore 的本地运行态目录，并在每个套件后硬检测日志是否还在。
log_dir="$root/memory/.aidp"
mkdir -p "$log_dir" 2>/dev/null || log_dir="$root"
log="$(mktemp "$log_dir/test-run.XXXXXX")"
trap 'rm -f "$log"' EXIT

# ── 并行执行（③）：默认串行，`RUN_JOBS=N`（N>1）时按 N 路并发 ──
# 每个套件写自己的日志与终态文件，主进程按登记顺序汇总——**输出格式、断言计数口径与退出码
# 与串行完全一致**，只是套件之间重叠执行。计数在子 shell 里算好落盘，主进程只做累加，
# 避免并发修改全局计数器。
jobs="${RUN_JOBS:-1}"
case "$jobs" in ''|*[!0-9]*) jobs=1 ;; esac
[ "$jobs" -lt 1 ] && jobs=1
work_dir="$(mktemp -d "$log_dir/test-run-jobs.XXXXXX")"
trap 'rm -f "$log"; rm -rf "$work_dir"' EXIT
suite_no=0
running=0
declare -a pending_titles=() pending_files=()

# ＄1=编号 ＄2=标题 其余=命令：在子 shell 里跑一个套件并落盘终态
run_one() {
  local idx="$1" title="$2"; shift 2
  local jlog="$work_dir/$idx.log" status="$work_dir/$idx.status"
  local code=0
  "$@" >"$jlog" 2>&1 || code=$?
  printf '%s\n' "$code" > "$status"
}
# ＄1=编号 ＄2=标题 ＄3=日志：打印并累计
collect() {
  local idx="$1" title="$2" jlog="$3" code="$4"
  echo ""
  echo "════════ ${title} ════════"
  if [ ! -f "$jlog" ]; then
    echo "⚠️ 本套件输出丢失（日志文件被外部清理）：${title} —— 断言计数未计入，子进程退出码 ${code}"
    lost_suites+=("$title")
    return
  fi
  cat "$jlog"
  local line
  line="$(grep -E '══ 结果：[0-9]+ passed / [0-9]+ failed' "$jlog" | tail -1)"
  if [ -n "$line" ]; then
    local p f s
    p="$(sed -E 's/.*结果：([0-9]+) passed.*/\1/' <<<"$line")"
    f="$(sed -E 's/.* ([0-9]+) failed.*/\1/' <<<"$line")"
    s="$(grep -oE '[0-9]+ skipped' <<<"$line" | grep -oE '[0-9]+' || true)"
    total_pass=$((total_pass + p))
    total_fail=$((total_fail + f))
    total_skip=$((total_skip + ${s:-0}))
  fi
  line="$(grep -E '^[0-9]+ passed, [0-9]+ failed' "$jlog" | tail -1)"
  if [ -n "$line" ]; then
    total_pass=$((total_pass + $(grep -oE '^[0-9]+' <<<"$line")))
    total_fail=$((total_fail + $(sed -E 's/.*, ([0-9]+) failed.*/\1/' <<<"$line")))
  fi
  if grep -q '"cases"' "$jlog" && ! grep -qE '══ 结果|^Ran [0-9]+ tests?' "$jlog"; then
    total_pass=$((total_pass + $(grep -cE '"ok": ?true' "$jlog" || true)))
    total_fail=$((total_fail + $(grep -cE '"ok": ?false' "$jlog" || true)))
  fi
  line="$(grep -E '^Ran [0-9]+ tests?' "$jlog" | tail -1)"
  if [ -n "$line" ]; then
    local n k unittest_summary
    n="$(grep -oE '[0-9]+' <<<"$line" | head -1)"
    unittest_summary="$(grep -E '^(Ran [0-9]+ tests?|OK($| \()|FAILED \()' "$jlog" | tail -1)"
    case "$unittest_summary" in
      OK*|FAILED*) ;;
      *) lost_suites+=("$title（unittest 终态缺失）"); n=0; code=1 ;;
    esac
    k="$(grep -oE 'skipped=[0-9]+' <<<"$unittest_summary" | grep -oE '[0-9]+' || true)"
    local uf ue
    uf="$(grep -oE 'failures=[0-9]+' <<<"$unittest_summary" | grep -oE '[0-9]+' || true)"
    ue="$(grep -oE 'errors=[0-9]+' <<<"$unittest_summary" | grep -oE '[0-9]+' || true)"
    total_pass=$((total_pass + n - ${k:-0} - ${uf:-0} - ${ue:-0}))
    total_fail=$((total_fail + ${uf:-0} + ${ue:-0}))
    total_skip=$((total_skip + ${k:-0}))
  fi
  if [ "$code" -ne 0 ]; then
    rc=1
    failed_suites+=("$title")
  fi
}
# run <标题> <命令...>：串行直跑；并行时入队，槽满即等一个
run() {
  local title="$1"; shift
  suites=$((suites + 1))
  suite_no=$((suite_no + 1))
  if [ "$jobs" -le 1 ]; then
    local code=0
    "$@" >"$log" 2>&1 || code=$?
    collect "$suite_no" "$title" "$log" "$code"
    return
  fi
  run_one "$suite_no" "$title" "$@" &
  pending_titles+=("$title"); pending_files+=("$suite_no")
  running=$((running + 1))
  while [ "$running" -ge "$jobs" ]; do
    wait -n 2>/dev/null || true
    running=$((running - 1))
    local i=0
    while [ "$i" -lt "${#pending_files[@]}" ]; do
      local fidx="${pending_files[$i]}" ftitle="${pending_titles[$i]}"
      if [ -f "$work_dir/$fidx.status" ]; then
        collect "$fidx" "$ftitle" "$work_dir/$fidx.log" "$(cat "$work_dir/$fidx.status")"
        pending_files=("${pending_files[@]:0:$i}" "${pending_files[@]:$((i+1))}")
        pending_titles=("${pending_titles[@]:0:$i}" "${pending_titles[@]:$((i+1))}")
      else
        i=$((i + 1))
      fi
    done
  done
}
# 并行收尾：等待剩余套件并按登记顺序汇总
drain() {
  [ "$jobs" -le 1 ] && return
  while [ "${#pending_files[@]}" -gt 0 ]; do
    wait -n 2>/dev/null || true
    local i=0
    while [ "$i" -lt "${#pending_files[@]}" ]; do
      local fidx="${pending_files[$i]}" ftitle="${pending_titles[$i]}"
      if [ -f "$work_dir/$fidx.status" ]; then
        collect "$fidx" "$ftitle" "$work_dir/$fidx.log" "$(cat "$work_dir/$fidx.status")"
        pending_files=("${pending_files[@]:0:$i}" "${pending_files[@]:$((i+1))}")
        pending_titles=("${pending_titles[@]:0:$i}" "${pending_titles[@]:$((i+1))}")
      else
        i=$((i + 1))
      fi
    done
  done
}


# ── 脚本本体（.aidp/scripts/）──
run "test_report_schema.py（报告数据契约）" python3 .aidp/scripts/tests/test_report_schema.py
run "test_commit_gate.py（提交前门禁 + 提交/推送分类）" python3 .aidp/scripts/tests/test_commit_gate.py
run "test_alloc_id.py（原子编号分配与作用域）" python3 .aidp/scripts/tests/test_alloc_id.py
run "test_test_ledger.py（测试复用与审查差量）" python3 .aidp/scripts/tests/test_test_ledger.py
run "test_test_scope.py（Sprint 单测推导 / run-scope 逐套记账 / worktree 全量复用）" python3 .aidp/scripts/tests/test_test_scope.py
run "test_entry_context.py（轻量与正式身份继承及完成门）" python3 .aidp/scripts/tests/test_entry_context.py
run "test_execution_policy.py（动作授权、预算及等价证据边界）" python3 .aidp/scripts/tests/test_execution_policy.py
run "test_budget_policy.py（并发硬限/总量软限预算、显式相关测试入口、选测增量缓存）" python3 .aidp/scripts/tests/test_budget_policy.py
run "test_dispatch_plan.py（light 并行派发判定与 prompt）" python3 .aidp/scripts/tests/test_dispatch_plan.py
run "test_select_related_tests.py（改动→相关测试白名单，不得全量）" python3 .aidp/scripts/tests/test_select_related_tests.py
run "test_test_command_guard.py（测试命令护栏与授权 fail closed）" python3 .aidp/scripts/tests/test_test_command_guard.py
run "test_test_baseline.py（已知失败基线 record/diff）" python3 .aidp/scripts/tests/test_test_baseline.py
run "test_scope_performance.py（范围缓存、共享计划与合批性能）" python3 .aidp/scripts/tests/test_scope_performance.py
run "test_verification_tools.py（项目工具链、静态包装器与真实检查分类）" python3 .aidp/scripts/tests/test_verification_tools.py
run "test_deployment_ops.py（SQL 台账渲染与已删子命令）" python3 .aidp/scripts/tests/test_deployment_ops.py
run "test_development_scope.py（开发前后统一风险与成本判据）" python3 .aidp/scripts/tests/test_development_scope.py
run "test_sprint_baseline.py（baseline_ref 确定性解析）" python3 .aidp/scripts/tests/test_sprint_baseline.py
run "test_audit_carryover.py（version-auditor 结转与升级计算）" python3 .aidp/scripts/tests/test_audit_carryover.py
run "test_autopilot_audit_authorization.py（终审授权与当前任务/version/build/父链）" python3 .aidp/scripts/tests/test_autopilot_audit_authorization.py
run "test_plan_ac.py（计划验收标准形式初筛）" python3 .aidp/scripts/tests/test_plan_ac.py
run "test_bugfix_scope.py（bugfix 台账按列解析）" python3 .aidp/scripts/tests/test_bugfix_scope.py
run "test_sql_reorg.py（SQL 整理语句守恒校验）" python3 .aidp/scripts/tests/test_sql_reorg.py
run "test_sprint_discovery.py（Sprint编号、启动和关闭发现一致性）" python3 .aidp/scripts/tests/test_sprint_discovery.py
run "test_light_task_flow.py（无Sprint命令串联与状态隔离）" python3 .aidp/scripts/tests/test_light_task_flow.py
run "test_sprint_dev_slices.py（轻量入口与formal阶段分片）" python3 .aidp/scripts/tests/test_sprint_dev_slices.py
run "test_light_task.py（light 单一入口 start/select/run/report）" python3 .aidp/scripts/tests/test_light_task.py
run "test_file_lock.py（跨平台文件锁与持久化：POSIX 跨进程真锁、Windows 契约模拟、无 fcntl 导入）" python3 .aidp/scripts/tests/test_file_lock.py
run "test_aidp_proc.py（进程树停止 / holder 持锁生命周期 / agent_loop 锁模式互斥）" python3 .aidp/scripts/tests/test_aidp_proc.py
run "test_build_unit_test.py（部署提交隔离执行与缓存）" python3 .aidp/scripts/tests/test_build_unit_test.py
run "test_unit_report.py（双路报告与终态口径）" python3 .aidp/scripts/tests/test_unit_report.py
run "test_aiauto_test_join.py（两路汇总与失败登记）" python3 .aidp/scripts/tests/test_aiauto_test_join.py
run "test_aiauto_parallel.py（两路真实并发与报告交接）" python3 .aidp/scripts/tests/test_aiauto_parallel.py
run "test_notify.py（里程碑通知：渠道渲染 / 签名 / 回落 / 退出码）" python3 .aidp/scripts/tests/test_notify.py
run "test_delivery_boundaries.py（通知诊断与交付补偿保持报告不可变）" python3 .aidp/scripts/tests/test_delivery_boundaries.py
run "cicd_watch.py --selftest（CICD 多提供方监听：脚本自带离线自测）" python3 .aidp/scripts/cicd_watch.py --selftest
run "test_agent_sync.py（多 Agent 装配：agent_env / agent_sync）" python3 .aidp/scripts/tests/test_agent_sync.py
run "test_guard_scripts.py（确定性护栏全套）" python3 .aidp/scripts/tests/test_guard_scripts.py
run "test_collector_readonly.py（基线采集器只读断言：数据库仅 SELECT / 配置中心仅 GET / 打码与硬编码口令告警）" python3 .aidp/scripts/tests/test_collector_readonly.py
run "test_release_gates.py（发布域：增量轨/只读采集/零残留总闸/推送状态）" python3 .aidp/scripts/tests/test_release_gates.py
run "test_version_reverse.py（/version --reverse：版本边界 / 证据校验 / 导航 README）" python3 .aidp/scripts/tests/test_version_reverse.py
run "test_version_identifier_policy.py（版本标识对齐：配置豁免 / 常量只告警 / 文档残留清单）" python3 .aidp/scripts/tests/test_version_identifier_policy.py
run "test_release_baseline_policy.py（发布基线策略：项目性质 visibility / 首版无增量轨 / 部署规则正文）" python3 .aidp/scripts/tests/test_release_baseline_policy.py
run "test_object_storage.py（默认自动建桶配置与静态提示）" python3 .aidp/scripts/tests/test_object_storage.py
run "test_constraint_provenance.py（来源标记 / 外部资源依赖 / 配置后果）" python3 .aidp/scripts/tests/test_constraint_provenance.py
run "test_sql_contract_hardening.py（SQL 词法与参照库执行边界）" python3 .aidp/scripts/tests/test_sql_contract_hardening.py
run "test_sql_split.py（部署 SQL 拆分 / PL/SQL 块与 `/` 检测 / 替换点统计）" python3 .aidp/scripts/tests/test_sql_split.py
run "test_sql_verify.py（SQL 逐条验证：缺省关闭 / 授权 / 汇总 / 打码 / 第 20 项核对）" python3 .aidp/scripts/tests/test_sql_verify.py
run "test_sql_plain.py（部署 SQL 只用普通 SQL：块 / 独占 `/` / 幂等置末尾 / 保护式 UPDATE / 替换点计数）" python3 .aidp/scripts/tests/test_sql_plain.py
run "test_config_increment.py（配置增量：键级 diff 生成 / 同名增量文件 / 键级一致 / 强度开关）" python3 .aidp/scripts/tests/test_config_increment.py
run "test_report_immutability.py（测试链：单一信源/不可变锁/renderMode/3i 窗口）" python3 .aidp/scripts/tests/test_report_immutability.py
run "test_report_finalize.py（定稿冻结事实 / 单轨终态 / 自定义基线）" python3 .aidp/scripts/tests/test_report_finalize.py
run "test_test_only_deploy_gate.py（test-only 无部署与坏状态阻止推进）" python3 .aidp/scripts/tests/test_test_only_deploy_gate.py
run "test_selftest_supplement_chain.py（自测补充续编与既有产物保护）" python3 .aidp/scripts/tests/test_selftest_supplement_chain.py
run "test_flow_baseline_writers.py（Python 封装写入方与注释反例）" python3 .aidp/scripts/tests/test_flow_baseline_writers.py
run "test_field_level_and_evidence.py（写读错层 / 保护面 / 落点收编）" python3 .aidp/scripts/tests/test_field_level_and_evidence.py
run "test_offchain_scope.py（约定41 链外动作边界 + 约定17 反向门）" python3 .aidp/scripts/tests/test_offchain_scope.py
run "test_baseline_archive.py（baseline 归档回落 + decisions 双信源）" python3 .aidp/scripts/tests/test_baseline_archive.py
run "test_unattended_recovery.py（无人值守失败处置 + 自动恢复）" python3 .aidp/scripts/tests/test_unattended_recovery.py
run "test_stop_guard.py（结束护栏所有阻止路径有界）" python3 .aidp/scripts/tests/test_stop_guard.py
run "test_diagnostic_authorization.py（排障复现授权与既有写集边界）" python3 .aidp/scripts/tests/test_diagnostic_authorization.py
run "test_pretool_guard.py（PreToolUse 入口护栏 + 测试范围护栏）" python3 .aidp/scripts/tests/test_pretool_guard.py
run "test_shell_write_targets.py（Bash 写入目标与官方围栏兼容）" python3 .aidp/scripts/tests/test_shell_write_targets.py
run "test_entry_gate.py（入口协议门判定）" python3 .aidp/scripts/tests/test_entry_gate.py
run "test_docker_host_user.py（容器以宿主用户运行包装）" python3 .aidp/scripts/tests/test_docker_host_user.py
run "test_unattended_edges.py（报告取证、参数透传与兼容路径）" python3 .aidp/scripts/tests/test_unattended_edges.py
run "test_dispatch_retry.py（派发退避上限与成功清零）" python3 .aidp/scripts/tests/test_dispatch_retry.py
run "test_cicd_deployment.py（部署监听、降级与即时冻结）" python3 .aidp/scripts/tests/test_cicd_deployment.py
run "test_planning_orchestration.py（版本规划编排层：计量 / 移交 / 并行回填 / PRD 行对账）" python3 .aidp/scripts/tests/test_planning_orchestration.py
run "test_aidp_json.py（JSON 单字段取值工具与禁止手写取值）" python3 .aidp/scripts/tests/test_aidp_json.py
run "test_aidp_scheduler.py（7×24 操作系统调度）" python3 .aidp/scripts/tests/test_aidp_scheduler.py
run "test_agent_sync_router.py（原生命令生成 + 参数保真）" python3 .aidp/scripts/tests/test_agent_sync_router.py
run "test_runtime_and_vcs.py（运行根解析 + VCS 能力降级）" python3 .aidp/scripts/tests/test_runtime_and_vcs.py
run "test_runtime_paths.py（下发运行路径抽象守卫）" python3 .aidp/scripts/tests/test_runtime_paths.py
run "test_command_skill_contracts.py（命令 ↔ SKILL 调用契约）" python3 .aidp/scripts/tests/test_command_skill_contracts.py
run "test_execution_contract_lite.py（精简执行契约 ↔ 权威枚举 三方对账）" python3 .aidp/scripts/tests/test_execution_contract_lite.py
run "test_ceremony_cards.py（里程碑通知矩阵）" python3 .aidp/scripts/tests/test_ceremony_cards.py
run "test_preflight_cache.py（同 tick 前置检查缓存）" python3 .aidp/scripts/tests/test_preflight_cache.py
run "test_batch_probe.py（批量阳性对照与快照还原）" python3 .aidp/scripts/tests/test_batch_probe.py
run "test_remaining_tools.py（上游工具真实调用边界）" python3 .aidp/scripts/tests/test_remaining_tools.py
run "test_doc_reference_guards.py（符号引用 / CLI 归属 / 私有痕迹 / README 登记 / 中文计数 / 陈旧短语 / user 来源）" python3 .aidp/scripts/tests/test_doc_reference_guards.py
run "test_convention_coverage.py（约定覆盖清单 1–41 无遗漏 / 引用脚本真实存在 / light-entry 动作→约定对照表）" python3 .aidp/scripts/tests/test_convention_coverage.py
run "test_skill_release.py（项目自研技能可选打包：空根不适用 / 包根布局 / 排除 / 语义版本裁剪 / dry-run）" python3 .aidp/scripts/tests/test_skill_release.py
run "test_assert_gate_ran.py（外部门读取完整性与零采集保护）" python3 .aidp/scripts/tests/test_assert_gate_ran.py

# ── 脚手架 skill 侧（skills/aidp-code-engineer/scripts/tests/）──
run "test_mirror.py（脚手架侧：本体→bundle 镜像）" python3 skills/aidp-code-engineer/scripts/tests/test_mirror.py
run "test_scaffold_lib.py（脚手架侧：脚手架库）" python3 skills/aidp-code-engineer/scripts/tests/test_scaffold_lib.py
run "test_runtime_layout.py（脚手架侧：Agent 原生运行包渲染）" python3 skills/aidp-code-engineer/scripts/tests/test_runtime_layout.py
run "test_installed_init_docs.py（脚手架侧：下发文档运行路径）" python3 skills/aidp-code-engineer/scripts/tests/test_installed_init_docs.py
run "test_scaffold_init.py（脚手架侧：init 冒烟/首版骨架/运行包布局）" python3 skills/aidp-code-engineer/scripts/tests/test_scaffold_init.py
run "test_scaffold_upgrade.py（脚手架侧：upgrade 覆盖保护/配置退役/分支策略/可选规则）" python3 skills/aidp-code-engineer/scripts/tests/test_scaffold_upgrade.py
run "test_scaffold_migrate.py（脚手架侧：migrate 与旧路由迁移/幂等/DSH 插件）" python3 skills/aidp-code-engineer/scripts/tests/test_scaffold_migrate.py
run "test_scaffold_preflight.py（脚手架侧：事务边界/预检/缓存/Agent 解析）" python3 skills/aidp-code-engineer/scripts/tests/test_scaffold_preflight.py
run "test_scaffold_verify.py（脚手架侧：运行包校验/Agent 适配/验证提示）" python3 skills/aidp-code-engineer/scripts/tests/test_scaffold_verify.py
run "test_scaffold_diagnostics.py（脚手架侧：升级通知诊断只读）" python3 skills/aidp-code-engineer/scripts/tests/test_scaffold_diagnostics.py
run "test_upgrade_baseline_loss.py（脚手架侧：旧基线丢失时的升级——静态退役表与未改动主记忆不入队）" python3 skills/aidp-code-engineer/scripts/tests/test_upgrade_baseline_loss.py
run "test_verify_guard_observability.py（脚手架侧：守卫编排可观测性与超时治理）" python3 skills/aidp-code-engineer/scripts/tests/test_verify_guard_observability.py
run "test_bundle_skill_mask.py（脚手架侧：bundle SKILL 遮名往返）" python3 skills/aidp-code-engineer/scripts/tests/test_bundle_skill_mask.py
run "test_sync_memory_md.py（脚手架侧：项目记忆文件同步）" python3 skills/aidp-code-engineer/scripts/tests/test_sync_memory_md.py
run "test_downstream_portability.py（脚手架侧：下游可移植性 —— bundle 布局 / skill 自举安装 / LF 确定性写入 / 非 UTF-8 控制台 / 漂移可观测性）" python3 skills/aidp-code-engineer/scripts/tests/test_downstream_portability.py
run "test_dsh_plugin_state.py（脚手架侧：DSH 扩展状态机 —— 已装不重复 add / 探测不到 ≠ 未安装 / add 后复查）" python3 skills/aidp-code-engineer/scripts/tests/test_dsh_plugin_state.py
run "test_migrate_detect.py（脚手架侧：子项目名取访问前缀 / 非标准目录落点 / 路径迁移对照表）" python3 skills/aidp-code-engineer/scripts/tests/test_migrate_detect.py
run "test_memory_unify.py（脚手架侧：记忆文件形态统一 —— 正文恒在 AGENTS.md / CLAUDE.md 恒为薄壳 / 旧项目三种形态迁移与幂等）" python3 skills/aidp-code-engineer/scripts/tests/test_memory_unify.py

# ── 渲染（需 node）──
if command -v node >/dev/null 2>&1; then
  run "test_report_render.js（报告渲染口径）" node .aidp/scripts/tests/test_report_render.js
  run "test_report_lightbox.js（截图灯箱缩放/拖拽交互）" node .aidp/scripts/tests/test_report_lightbox.js
  run "test_release_unit_report.js（发布报告联合测试结论）" node .aidp/scripts/tests/test_release_unit_report.js
else
  echo ""
  echo "⏭️ 无 node → 跳过 test_report_render.js / test_report_lightbox.js / test_release_unit_report.js（渲染与交互类断言需 node）"
  total_skip=$((total_skip + 3))
fi

# 并行模式：收尾等待剩余套件，并按登记顺序汇总（串行时是空操作）
drain

echo ""
echo "════════════════════════════════════════"
echo "套件 ${suites} 个 · 断言 ${total_pass} passed / ${total_fail} failed / ${total_skip} skipped"
if [ ${#lost_suites[@]} -gt 0 ]; then
  echo "⚠️ 有 ${#lost_suites[@]} 个套件的输出丢失、断言数未计入上面的总数：${lost_suites[*]}"
  echo "   （判定仍以各套件退出码为准；要拿准确计数请单独重跑这些套件）"
fi
if [ $rc -eq 0 ]; then
  echo "✅ 全部单测通过"
else
  echo "❌ 有单测失败：${failed_suites[*]}"
fi

# 全量回归收尾：清掉本次（及历史中断遗留的）测试临时目录，避免 /tmp 累积成千上万目录拖慢
# 后续 mkdtemp/rmtree。只删无进程占用的测试前缀目录，正在用的自动跳过；失败不影响退出码。
python3 .aidp/scripts/tests/cleanup_tmp_test_leftovers.py 2>/dev/null || true

exit $rc
