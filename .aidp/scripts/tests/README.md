# .aidp/scripts/tests/ — 确定性脚本回归单测

防「产出即错、直到人肉发现才知道」——把发现时机前移到脚本产出时。覆盖四条链路：**AI 报告**（契约 + 渲染）、**提交前门禁与推送分类**、**里程碑通知 / 多 Agent 装配**、**确定性护栏**。

> ★ **新增测试文件必须【同时】登记进 `run.sh` 与下方文件表**：漏登 `run.sh` = 该套件永远绿不了也红不了（`test_guard_scripts.py` 的「run.sh 收录全部 test_* 文件」用例会机器回检）；漏登文件表 = 维护者按表核对时会以为它不存在，改动相关脚本时不会想到要跑它。

**执行范围以根 `AGENTS.md`「维护验证：默认按影响范围」为准**：日常选择下表中受影响的测试或用例；审计、提交本身不要求全量。需要完整验收时，在仓库根运行 `bash .aidp/scripts/tests/run.sh`，末尾汇总「套件数 · 断言 passed / failed / skipped」，任一套件失败即非零退出。可按核数提速：`RUN_JOBS=N bash .aidp/scripts/tests/run.sh`（默认 1 = 串行；套件输出顺序、计数口径与退出码不变）。它已包含脚手架侧测试，无需再单独重复跑整个脚手架测试目录。

| 文件 | 覆盖 | 运行 | 依赖 |
|------|------|------|------|
| `test_report_schema.py` | `emit-report.py` 数据契约校验（`validate_payload`）+ `buildNo` 派生 + **示例文件自校验（示例即契约、永不分叉）** + 改坏必红 | `python3 .aidp/scripts/tests/test_report_schema.py` | Python 标准库；③④ 加载 JS 示例需 `node`（缺则跳过、非失败） |
| `test_report_render.js` | 渲染口径（`pct` 经渲染路径：0.84→84%、100.0→100% 不出 10000%）+ 坏数据健壮性（risks 分组对象不白屏 / cases 别名无 undefined / 无 buildNo 不 `#undefined`） | `node .aidp/scripts/tests/test_report_render.js` | `node` |
| `test_report_lightbox.js` | 截图灯箱交互：滚轮缩放（含以光标为锚点、上下限、阻止页面滚动）、放大后拖拽平移、双击复位、换图重置。⛔ 判据是**真触发 wheel/mousedown 再断言 transform**，不是「源码里有没有 wheel 字样」——那种字符串匹配改坏了照样绿 | `node .aidp/scripts/tests/test_report_lightbox.js` | `node` |
| `test_release_unit_report.js` | 发布测试报告独立保留实测/单测事实，失败与未核验不判绿，历史兼容 | `node .aidp/scripts/tests/test_release_unit_report.js` | Node.js |
| `test_commit_gate.py` | `commit_gate.py`（约定 24）：模板项目判定 / 业务代码与纯脚手架判定 / 约定 22 台账积压（stale、多态识别、已级联未清理、归档标记、格式漂移）/ `suspected_cascade_bypass` / 约定 41 `offchain` 档位 / `pending_cicd` 推送 advisory 提示（未启用不检查、不读 baseline、不计债） / CLI 退出码 0·3 与 `--quiet` 告警恒打印 / `commit_gate.enabled` 总开关；另含 `classify_commit_change`（gitlink/嵌套仓/配置类保守分类、`--head`、空 `--base-ref`）· `classify_push` 只读分类（不落盘、fail-closed）及「提交→推送」前后 `git status` 无脚本改动的验收 | `python3 .aidp/scripts/tests/test_commit_gate.py` | Python 标准库 + `git` |
| `test_alloc_id.py` | 原子号段分配：历史取号、作用域交叠、账本损坏、空洞与引用、并发锁 | `python3 .aidp/scripts/tests/test_alloc_id.py` | Python 标准库、POSIX 文件锁 |
| `test_test_ledger.py` | 真实测试执行与PASS复用：内容树、范围/命令/环境/输入隔离、并发、失败与树漂移、验收快照及差量 | `python3 .aidp/scripts/tests/test_test_ledger.py` | Python 标准库、POSIX 文件锁、Git |
| `test_test_scope.py` | Sprint 单测确定性推导（按运行器分组、无对应单测、无运行器、不回落全量）+ `run-scope` 逐套记账（PASS 复用/FAIL/EMPTY）+ 全量单测 worktree 账本复用（清理后仍命中） | `python3 .aidp/scripts/tests/test_test_scope.py` | Python 标准库、Git |
| `test_entry_context.py` | 轻量/正式身份、嵌套续跑、正式子任务、真实完成门及族义务 | `python3 .aidp/scripts/tests/test_entry_context.py` | Python 标准库、Git |
| `test_execution_policy.py` | 分离动作授权、共享预算、无变化工具失败终止与显式等价证据 | `python3 .aidp/scripts/tests/test_execution_policy.py` | Python 标准库、临时 Git |
| `test_budget_policy.py` | 并发硬限 + 总量软限预算：软限降级顺序、用户硬上限与恢复路径、并发槽位排队/释放/父子共池、显式相关测试入口、导入事实增量缓存与断点续扫、步骤超时无隐藏上限、旧配置迁移 | `python3 .aidp/scripts/tests/test_budget_policy.py` | Python 标准库、临时 Git |
| `test_dispatch_plan.py` | 并行判定（互不相交写集+读写阈值）、冲突文件、串行原因、子 Agent prompt 必带项、输入错误退出 2 | `python3 .aidp/scripts/tests/test_dispatch_plan.py` | Python 标准库 |
| `test_select_related_tests.py` | 改动→相关测试白名单：命名约定回退（py/java/go/ts）、未跟踪文件、unmapped、不得全量、上下文 task_id 命名白名单、输入错误退出 2 | `python3 .aidp/scripts/tests/test_select_related_tests.py` | Python 标准库、临时 Git |
| `test_test_command_guard.py` | 测试命令护栏：无参数/目录拒绝、白名单子集、ruff 仅改动文件、git stash 拒绝、`--allow-full` 缺授权 fail closed 与真实 autopilot 授权放行、wrap/background/changed | `python3 .aidp/scripts/tests/test_test_command_guard.py` | Python 标准库、临时 Git |
| `test_test_baseline.py` | 已知失败基线 record/diff：新失败差集、日志/JUnit 解析、基线缺失与未执行拒绝比较 | `python3 .aidp/scripts/tests/test_test_baseline.py` | Python 标准库 |
| `test_scope_performance.py` | 同树分析缓存、资源映射、子模块指纹、计划去重与安全合批 | `python3 .aidp/scripts/tests/test_scope_performance.py` | Python 标准库、临时 Git |
| `test_verification_tools.py` | 项目配置与 CI 验证命令选择、语法/lint/类型/编译/单测分类、只读 shell/容器边界 | `python3 .aidp/scripts/tests/test_verification_tools.py` | Python 标准库、离线工具替身 |
| `test_deployment_ops.py` | sql-ledger 渲染、sql-applied 当前哈希绑定与 batch 真围栏取父版本、已删子命令拒绝与零落盘 | `python3 .aidp/scripts/tests/test_deployment_ops.py` | Python 标准库、临时 Git、离线命令替身 |
| `test_development_scope.py` | 风险与文件成本分离、真实SQL差异与基线不确定性 | `python3 .aidp/scripts/tests/test_development_scope.py` | Python 标准库、临时 Git |
| `test_sprint_baseline.py` | `baseline_ref` 解析：契约卡/透传/工作区未提交/merge-base≠HEAD/none，非祖先与选项形态拒绝，无 Git 标注 | `python3 .aidp/scripts/tests/test_sprint_baseline.py` | Python 标准库、临时 Git |
| `test_audit_carryover.py` | version-auditor 结转：轮次 +1、Important 连续 3 轮升级 Critical、Warning 不升级、回检轮次与升级标记、零重合 WARN | `python3 .aidp/scripts/tests/test_audit_carryover.py` | Python 标准库 |
| `test_plan_ac.py` | 计划验收标准形式初筛：空白/占位/套话/过短无落点命中、链接与反引号命令放行、随附样例零命中 | `python3 .aidp/scripts/tests/test_plan_ac.py` | Python 标准库 |
| `test_bugfix_scope.py` | bugfix 台账按列解析：全闭环不误判 P0、未闭环 P0 计数、Sprint 过滤、认不出的行 exit 1、旧整行 grep 误判复现 | `python3 .aidp/scripts/tests/test_bugfix_scope.py` | Python 标准库 |
| `test_sql_reorg.py` | SQL 整理语句守恒：多重集合比对、0 条与空侧 fail-closed、回滚脚本排除 | `python3 .aidp/scripts/tests/test_sql_reorg.py` | Python 标准库 |
| `test_sprint_discovery.py` | 计划分册/启动/归档/关闭共同发现，保留证据分域 | `python3 .aidp/scripts/tests/test_sprint_discovery.py` | Python 标准库、临时 Git |
| `test_light_task_flow.py` | 默认开发/修复的相关单测闭环、断言修改必实跑、明确跳过的受限结论；临时 Git/离线部署复用测试证据，重复收尾不重放，已有 Sprint 字节不变 | `python3 .aidp/scripts/tests/test_light_task_flow.py` | Python 标准库、Git、离线部署替身 |
| `test_sprint_dev_slices.py` | light 入口 ≤6KB、一次身份路由和返回、formal A/B 阶段可达、原子片与关键围栏可提取；显式 Sprint / fork / bind-sprint 绑定、会话隔离、空写集 revise 后续跑 | `python3 .aidp/scripts/tests/test_sprint_dev_slices.py` | Python 标准库、Bash |
| `flow_test_helpers.py` | 测试显式读取指定 sprint-dev 权威分片，不回退旧单文件或递归聚合；由上述分片及命令契约测试调用 | — | Python 标准库 |
| `test_light_task.py` | light 单一入口 start/select/run/report/all：任务继承与会话绑定、分支策略拒绝、选测与白名单、通过/失败退出码、unmapped 处置、守卫拒绝与运行目录接线、baseline 可入库 | `python3 .aidp/scripts/tests/test_light_task.py` | Python 标准库、临时 Git |
| `test_file_lock.py` | 跨平台文件锁（POSIX 真实跨进程 shared/exclusive/非阻塞/阻塞/释放）、Windows LockFileEx 调用契约（注入假 kernel32，**模拟不证明真机**）、无 fcntl 环境导入、目录 fsync 替换策略、台账保存在 Windows 分支下的行为 | `python3 .aidp/scripts/tests/test_file_lock.py` | Python 标准库；Windows 真机未测 |
| `test_aidp_proc.py` | 进程树：POSIX 真实超时整树停止（含孙进程）、取消、正常完成不误杀；holder 持锁整条命令期间、忙碌跳过、锁打开失败不执行、SIGTERM 先停树再释放；Windows Job Object 调用契约（**模拟**）；agent_loop python 锁模式并发互斥与无解释器明确失败 | `python3 .aidp/scripts/tests/test_aidp_proc.py` | Python 标准库；Windows 真机未测 |
| `test_build_unit_test.py` | 部署完整提交隔离执行、并发缓存、超时清理 | `python3 .aidp/scripts/tests/test_build_unit_test.py` | Python 标准库、Git、Node（报告渲染） |
| `test_unit_report.py` | 全量单测/实测独立展示、缺证据不能通过、旧报告兼容 | `python3 .aidp/scripts/tests/test_unit_report.py` | Python 标准库、Git、Node（报告渲染） |
| `test_aiauto_test_join.py` | 单测失败幂等登记、未核验不冻结、准发布状态 | `python3 .aidp/scripts/tests/test_aiauto_test_join.py` | Python 标准库、Git、Node（报告渲染） |
| `test_aiauto_parallel.py` | 真实并行替身、执行器→报告→状态汇总、不同build复跑 | `python3 .aidp/scripts/tests/test_aiauto_parallel.py` | Python 标准库、Git、Node（报告渲染） |
| `test_notify.py` | `notify.py`（约定 32）：feishu / dingtalk / wecom / lark-cli / command 渠道渲染与发送、飞书 · 钉钉签名、`--auto` 渠道回落、`--sender`、`--print-only` / `--json` 结构、退出码 0/1/2/3、项目名解析与 `--check-name`、发送成功才登记台账 | `python3 .aidp/scripts/tests/test_notify.py` | Python 标准库（本地 127.0.0.1 HTTP 桩 + 假 lark-cli，不联网） |
| `test_delivery_boundaries.py` | 通知配置本地诊断、受管缺键补齐、上传失败回落与只补交付 | `python3 .aidp/scripts/tests/test_delivery_boundaries.py` | Python 标准库、离线替身 |
| `cicd_watch.py --selftest`（脚本自带，非本目录文件） | CICD 多提供方监听（`cicd_watch.py` + `cicd_providers.py`）的离线自测，由 `run.sh` 一并调起 | `python3 .aidp/scripts/cicd_watch.py --selftest` | Python 标准库 |
| `test_agent_sync.py` | `agent_env.py`（detect / memory-file / `--self-check`）+ `agent_sync.py`（临时 git 仓库装配 Claude Code / Codex / DeepSeek Harness、记忆文件搬迁、幂等、`--check` 漂移、copy 模式、清理与合并、`--self-check`） | `python3 .aidp/scripts/tests/test_agent_sync.py` | Python 标准库 + `git` |
| `test_guard_scripts.py` | 确定性护栏全套（分组清单见下方「test_guard_scripts.py 分组」——**该表是唯一信源**，其它文档只放指针、不复制清单也不复制组数） | `python3 .aidp/scripts/tests/test_guard_scripts.py` | Python 标准库；脚手架内部集成断言默认执行，缺少必要外部工具时按具体用例报告 SKIP |
| `test_baseline_archive.py` | baseline 归档/迁移链路（`baseline_archive` 归档范围 + 墓碑判据 + `baseline_edit get` 归档回落 + `autopilot_decisions` 双信源） | `python3 .aidp/scripts/tests/test_baseline_archive.py` | Python 标准库 |
| `test_field_level_and_evidence.py` | 写读错层（`decidable_skips` 版本级/build 级）+ memory 保护面 + flock 锁路径单一信源 + 运行时产物落点收编（`aidp_paths` / `aidp_config` / `commit_gate` 同口径） | `python3 .aidp/scripts/tests/test_field_level_and_evidence.py` | Python 标准库 |
| `test_offchain_scope.py` | 约定 41 链外档位（`commit_gate.py::offchain_budget` 的 XS/S/M/L 分档与动作预算）+ 链外推送只读提示、不落盘不计债 + 约定 17 反向门 | `python3 .aidp/scripts/tests/test_offchain_scope.py` | Python 标准库 |
| `test_version_reverse.py` | `version_reverse.py`（`/version --reverse`）：`window` 版本边界（tag 对 / 日期 / 自有 tag / 缺边界 / 空窗口）、`check` 证据校验（标注与 commit_gate 同一常量、结果列恒未执行、类与文件存在性、凭据 internal 降级）、`nav` 导航 README（索引锚互斥、不改已有 README） | `python3 .aidp/scripts/tests/test_version_reverse.py` | Python 标准库 + git |
| `test_version_identifier_policy.py` | `check_version_identifier.py` 项目级策略：配置声明（`version_identifier.exempt_paths/exempt_names/extra_names`）、code-constant 默认只告警并标注外部契约风险、`--apply` 后文档残留旧版本串清单、规则版本串默认不检出 | `python3 .aidp/scripts/tests/test_version_identifier_policy.py` | Python 标准库 |
| `test_object_storage.py` | 自动建桶唯一配置读取、缺省/关闭/非法值、类内写入线索、文案来源、读取失败与统一自检 | `python3 .aidp/scripts/tests/test_object_storage.py` | Python 标准库 |
| `test_constraint_provenance.py` | 来源标记、外部资源依赖表与配置注释后果双侧对照及发布入口 | `python3 .aidp/scripts/tests/test_constraint_provenance.py` | Python 标准库 |
| `test_sql_contract_hardening.py` | 字符串/注释安全拆分、块豁免边界、单轨选择、预期错误与状态变化停止 | `python3 .aidp/scripts/tests/test_sql_contract_hardening.py` | Python 标准库 |
| `test_sql_split.py` | `sql_split.py`：分号安全拆分（注释 / 字符串 / q-quote 里的分号不拆）、PL/SQL 块与独占一行 `/` 检测（含注释 / 字符串误报反例、事务 `BEGIN;` 不算块）、豁免标注、替换点统计 | `python3 .aidp/scripts/tests/test_sql_split.py` | Python 标准库 |
| `test_sql_verify.py` | `sql_verify.py`（约定 37.3-12 / 37.3-13）：离线拆分 / 替换点统计、缺省关闭与未授权拒绝执行、授权后逐条执行汇总（成功 / 预期内报错 / 意外报错）、DML 回滚、打码、缺驱动提示、含块脚本拒绝、执行器可插拔、`aidp_config` 三层键 / 授权记录、`release_baseline_check` 第 20 项核对 | `python3 .aidp/scripts/tests/test_sql_verify.py` | Python 标准库（sqlite3 作参照库驱动） |
| `test_sql_plain.py` | 部署 SQL 只用普通 SQL（约定 37.3-11 / 37.3-12）：`release_baseline_check.py` 第 19 项（块 / `/` / 豁免 / 无法幂等语句置末尾 / 保护式 UPDATE 头注释 / 替换点计数） | `python3 .aidp/scripts/tests/test_sql_plain.py` | Python 标准库 |
| `test_config_increment.py` | 配置增量（约定 37.5）：`config_increment.py` 键级 diff / 生成（键值型、指令型提示、首版跳过）、`release.config_increment_gate` 读取与缺省 WARN / 显式 ERROR、`release_baseline_check.py` 的增量同名文件 / 键级一致检查 | `python3 .aidp/scripts/tests/test_config_increment.py` | Python 标准库 |
| `test_release_baseline_policy.py` | 发布基线策略：`project.visibility` 读取 API / CLI、`release_baseline_check.py` 的凭据降级（internal → INFO）与引导层口令同形、首个版本缺增量轨 INFO 跳过、约定 37 新增判据（部署 SQL 不得手改 / 结构性数据行 / 值来源分类 / 部署资产边界）的规则正文 | `python3 .aidp/scripts/tests/test_release_baseline_policy.py` | Python 标准库 |
| `test_collector_readonly.py` | 基线采集器只读断言（`check_collector_readonly.py`：数据库仅 SELECT / 配置中心仅 GET、注释与 `out/` 不计、硬编码口令与缺打码告警、规约文档引用校验） | `python3 .aidp/scripts/tests/test_collector_readonly.py` | Python 标准库 |
| `test_release_gates.py` | 发布期硬门（`check_release_residual_gate.py` 等的双侧对照 + 各脚本 `--self-check`） | `python3 .aidp/scripts/tests/test_release_gates.py` | Python 标准库 |
| `test_report_finalize.py` | 报告内冻结事实、定稿重试保持结论、未收敛状态及自定义 baseline | `python3 .aidp/scripts/tests/test_report_finalize.py` | Python 标准库 |
| `test_test_only_deploy_gate.py` | 真实 test-only 围栏无部署阻塞、坏状态拒绝、已有部署复用 | `python3 .aidp/scripts/tests/test_test_only_deploy_gate.py` | Python 标准库 + Bash |
| `test_selftest_supplement_chain.py` | fresh 与补充分路、增量续编、索引追加与只读基线保护 | `python3 .aidp/scripts/tests/test_selftest_supplement_chain.py` | Python 标准库 + Bash |
| `test_flow_baseline_writers.py` | 真实 Python subprocess 写入与注释、无关程序反例 | `python3 .aidp/scripts/tests/test_flow_baseline_writers.py` | Python 标准库 |
| `test_report_immutability.py` | 报告不可变门（已 finalize build 的篡改检出 + skeleton 期前移）+ driver 如实性窗口 + `renderMode` 取证来源 | `python3 .aidp/scripts/tests/test_report_immutability.py` | Python 标准库 |
| `test_unattended_recovery.py` | 无人值守失败处置与自动恢复：`autopilot_fail_handle.py --command` 按链路取唤醒源、同 reason 冻结幂等、未达阈不发通知、冻结写本地告警台账 `memory/.aidp/alerts.jsonl`；`autopilot_unfreeze.py` 环境类复探（退避 + 上限）/ `--clear` / `--manual`；推送围栏「合并到部署源」失败即中止并切回开发分支、`DEV_BRANCH` 登记；`autopilot_tech_boundary.py` 技术边界预确认判定 | `python3 .aidp/scripts/tests/test_unattended_recovery.py` | Python 标准库 |
| `test_stop_guard.py` | 缺build与handback失败的Stop阻止上限、告警去重及成功清计数 | `python3 .aidp/scripts/tests/test_stop_guard.py` | Python标准库、真实hook进程 |
| `test_diagnostic_authorization.py` | 排障规则入口可达、只读请求不另设门、代码写集与 live/full 授权不放宽 | `python3 .aidp/scripts/tests/test_diagnostic_authorization.py` | Python 标准库 |
| `test_pretool_guard.py` | PreToolUse hook 真实进程：跳过入口协议改 `code/**` 被阻断并提示补哪一步、已 resolve + 已读 branch-policy 放行、非 `code/**` 不受影响、无参 pytest / run_tests 目录 / `git stash` 阻断、Codex apply_patch 补丁头路径、独立逃生舱与配置开关、校验异常拒绝及留痕 | `python3 .aidp/scripts/tests/test_pretool_guard.py` | Python 标准库、真实 hook 进程 |
| `test_shell_write_targets.py` | Bash 写目标、条件元数据、未知动态拒绝与可信 tick 引导解析 | `python3 .aidp/scripts/tests/test_shell_write_targets.py` | Python 标准库 |
| `test_docker_host_user.py` | `docker_host_user.py` 补 `--user`、容器内 `-u` 不算、脚本 `--check` 续行/豁免/退出码 | `python3 .aidp/scripts/tests/test_docker_host_user.py` | Python 标准库 |
| `test_entry_gate.py` | `entry_gate.py` 入口协议判定（resolve 上下文新鲜期 / 归属 / 状态、branch-policy 读取标记、formal/tick 同门、只读身份切换不得复用旧写权限）及 `aidp_config.py branch-policy` 落标记 | `python3 .aidp/scripts/tests/test_entry_gate.py` | Python 标准库 + `git` |
| `test_unattended_edges.py` | JSON渲染取证正反例、实测参数、脏树默认及旧运行路径说明 | `python3 .aidp/scripts/tests/test_unattended_edges.py` | Python标准库、Bash |
| `test_autopilot_audit_authorization.py` | 终审真实授权（docs-audit 来源、NOT_REQUESTED 与 UNVERIFIED 边界）、按版本/build/父链定位只读测试子上下文、旧 build 收尾不推进游标 | `python3 .aidp/scripts/tests/test_autopilot_audit_authorization.py` | Python 标准库 |
| `test_aidp_json.py` | `aidp_json.py` 取值语义、缺字段退出码 2、禁止命令/流程新增手写单字段取值 | `python3 .aidp/scripts/tests/test_aidp_json.py` | Python 标准库 |
| `test_dispatch_retry.py` | C1/C2退避封顶、无唤醒源失败处置、成功清零及实际规划围栏 | `python3 .aidp/scripts/tests/test_dispatch_retry.py` | Python标准库、Bash |
| `test_cicd_deployment.py` | CICD降级probe、need-accept边界、即时冻结及成功出口 | `python3 .aidp/scripts/tests/test_cicd_deployment.py` | Python标准库、离线提供方替身 |
| `test_planning_orchestration.py` | 版本规划编排层：SKILL 阶段计量与 `规划耗时.md` 渲染 / `--qr-level` 透传与移交清单结清门（用各 SKILL 自己的 `qr_orchestration.py` 写清单对账）/ Critical 维度永不移交 / `--fast` 发布前补审 / PRD 行对账表 / 计划‖自测并行回填围栏实跑 / Sprint 开工范围与真实归档门 | `python3 .aidp/scripts/tests/test_planning_orchestration.py` | Python 标准库 + bash |
| `test_aidp_scheduler.py` | `aidp_scheduler.py`（7×24 操作系统调度）：systemd / crontab / launchd / schtasks 渲染、周期解析、install / uninstall / status、心跳巡检告警、`agent_loop.sh --once` 参数补齐 | `python3 .aidp/scripts/tests/test_aidp_scheduler.py` | Python 标准库 |
| `test_agent_sync_router.py` | Codex / DeepSeek Harness 原生命令生成、Codex frontmatter 与 `$ARGUMENTS` 正文保真、命令/SKILL 重名保护、`--check` 漂移、gitignore 托管块去重 | `python3 .aidp/scripts/tests/test_agent_sync_router.py` | Python 标准库 + `git` |
| `test_runtime_and_vcs.py` | `.aidp` / `.claude` / `.agents` 平铺运行根 + 降层前嵌套旧形态（`.claude/aidp` / `.agents/aidp`）的运行根与项目根解析、环境覆盖路径 containment、`git|none` 能力检测、开发者身份四级回落、`unsupported: vcs-disabled` 结构 | `python3 .aidp/scripts/tests/test_runtime_and_vcs.py` | Python 标准库；Git 阳性用例用临时仓库（不可用则仅该用例跳过） |
| `test_runtime_paths.py` | 下发运行契约中的 `{{AIDP_HOME}}`、根 `.aidp/` 硬编码和渲染态未解析 token 守卫 | `python3 .aidp/scripts/tests/test_runtime_paths.py` | Python 标准库 |
| `test_command_skill_contracts.py` | 命令 ↔ SKILL 调用契约：脚手架调用形态、SQL 两轨、CVL 仅验收与基线/分级边界、bugfix 输入面、质量门委派、发布欠账、写前快照；实跑 aiauto 四格式截图归集与最新轮覆盖、client_mcp 新旧声明、gen_report 失败不收敛/巡检分流、SPA 字段映射 | `python3 .aidp/scripts/tests/test_command_skill_contracts.py` | Python 标准库 + `git` + bash + `jq` |
| `test_remaining_tools.py` | 探针红绿还原、缓存输出/身份、整版预算、用例延期收口、Phase 生命周期、阶段族过滤与解冻、版本事实快照指纹、约定 38 反向对账 | `python3 .aidp/scripts/tests/test_remaining_tools.py` | Python 标准库；bash |
| `test_batch_probe.py` | 批量阳性对照：阴性侧必须绿、阳性侧变红、失败后按快照还原目标文件 | `python3 .aidp/scripts/tests/test_batch_probe.py` | Python 标准库 |
| `test_preflight_cache.py` | 前置检查成功结论按 run_id + 输入指纹缓存，失败不缓存、跨 tick 不复用 | `python3 .aidp/scripts/tests/test_preflight_cache.py` | Python 标准库 |
| `test_ceremony_cards.py` | full / incremental / test-only 的部署与静态分支期望通知集 | `python3 .aidp/scripts/tests/test_ceremony_cards.py` | Python 标准库 |
| `test_execution_contract_lite.py` | 精简执行契约 ↔ 权威枚举的三方对账：`auto-test-runner/references/execution-contract-lite.md`（执行子 Agent 默认只读这一份）把 `status` / `block_reason` / `execution_mode` / `mechanism` / `entry_kind` 五组枚举**抄了一遍**，本套件逐组比对它与 `scripts/check_result.py` 常量、`assets/result-schema.json` 的 `$field_notes`。⛔ 每个用例先断言「解析到的枚举值个数 > 0」——本门的失效形态与通过同形（正则认不出写法 ⇒ 空集合相等 ⇒ 绿） | `python3 .aidp/scripts/tests/test_execution_contract_lite.py` | Python 标准库 |
| `test_doc_reference_guards.py` | 文档引用与开源卫生三道门，及后补四道文档描述面守卫（`check_readme_registry.py` README 登记 / `check_cn_count_claims.py` 中文数字计数 / `check_stale_phrases.py` 陈旧短语黑名单 / `check_identity_source.py` 扫描面扩到 `agents/` 与 `docs/init/`，另 `check_loop_examples.py` 的 `--no-loop` 判据在 `test_guard_scripts.py`）：`check_code_symbol_refs.py`（`脚本::符号` 存在性）/ `check_cli_invocation.py`（子命令与 flag 归属）/ `check_private_markers.py`（内网地址 / 主机名 / MCP 服务名 / 下游项目名 / 示例子项目名 / 本地名单）双侧对照 + `--self-check` | `python3 .aidp/scripts/tests/test_doc_reference_guards.py` | Python 标准库 |
| `test_convention_coverage.py` | `reference/约定覆盖清单.md` 与 `light-entry.md`「动作 → 必读约定」表：约定 1–41 逐条恰好一行且与 `core-conventions.md` 编号一致、状态取值合法、表内引用的脚本 / hook / 函数真实存在、标 A/B/C 的行写出检查名、对照表并集覆盖全部编号、指针与 README 登记 | `python3 .aidp/scripts/tests/test_convention_coverage.py` | Python 标准库 |
| `test_skill_release.py` | `skill_release.py`：项目自研技能的可选版本化打包 / 裁剪 —— 空技能根 `applicable:false` 且不建目录、缺 version / 目录名与 name 不符 / manifest 版本漂移报错、包根布局与排除项、语义版本倒序裁剪、`--dry-run` 不写盘、`--all` 逐技能打包、`--self-check` | `python3 .aidp/scripts/tests/test_skill_release.py` | Python 标准库 |
| `test_assert_gate_ran.py` | 外部机器门读取不完整不通过，空输入豁免不可吞读取错误，混合失败保留质量详情及原始诊断 | `python3 .aidp/scripts/tests/test_assert_gate_ran.py` | Python 标准库 |
| **脚手架侧（不在本目录、由 `run.sh` 一并调起）** | `skills/aidp-code-engineer/scripts/tests/` 下的 `test_mirror.py` / `test_scaffold_lib.py` / `test_runtime_layout.py` / `test_installed_init_docs.py` / `test_scaffold_init.py` / `test_scaffold_upgrade.py` / `test_scaffold_migrate.py` / `test_scaffold_preflight.py` / `test_scaffold_verify.py` / `test_scaffold_diagnostics.py` / `test_verify_guard_observability.py` / `test_bundle_skill_mask.py` / `test_sync_memory_md.py` / `test_downstream_portability.py` / `test_dsh_plugin_state.py` / `test_migrate_detect.py` / `test_memory_unify.py` / `test_upgrade_baseline_loss.py` | 见 `run.sh`「脚手架 skill 侧」段 | Python 标准库 |
| `cleanup_tmp_test_leftovers.py` | 清理测试遗留的 `/tmp/tmp*`、`/tmp/aidp-*` 临时目录（只删无进程占用的；只读文件先放开权限）。`run.sh` 收尾自动调用；审计任务完成后手工跑一次。**模板专属、不下发** | `python3 .aidp/scripts/tests/cleanup_tmp_test_leftovers.py [--dry-run] [--json]` | Python 标准库 |
| `sync_group_table.py` | 维护工具：把 `test_guard_scripts.py` 的实跑分组同步进本 README 的分组表 | `python3 .aidp/scripts/tests/sync_group_table.py` | Python 标准库 |
| `fixtures/*.js` | AI 报告数据缺陷形态的回归样本（脱敏） | — | — |
| `run.sh` | 一次跑全部 | `bash .aidp/scripts/tests/run.sh` | 同上 |

## 范围测试成本复现（手动）

`benchmark_scope_cost.py` 使用临时 Git 仓库和真实 unittest 比较同一冻结输入下的 derive、依赖分析、内容快照、测试进程、scope/ledger 字节数及耗时。例：`python3 .aidp/scripts/tests/benchmark_scope_cost.py --repo . --out memory/.aidp/scope-cost.json --files 16`。`--files` 支持 1–512；前后比较保持脚本、解释器与文件数一致，只切换 `--repo` 指向的实现。该工具不加入 `run.sh`，避免日常验证重复跑性能夹具；本地进程数据不代表真实容器或下游全量业务测试的耗时。

`benchmark_light_selection.py` 比较单文件修改的冷缓存与再次修改后的增量选测：固定 3402 文件、200 个 Python 测试及 3000 个无关 Java 文件，真实执行选中 unittest。例：`python3 .aidp/scripts/tests/benchmark_light_selection.py --scripts .aidp/scripts --out /tmp/light-cost.json`。前后保持该脚本和解释器一致，仅切换 `--scripts`；输出选测/端到端耗时、选中文件、白名单一致性、真实 verdict、指纹内容读取次数和重算候选数。`fingerprint_reads` 不包括 AST 解析器自身读取，不冒充总 I/O；不纳入 `run.sh`，未测下游或真实容器。

## test_guard_scripts.py 分组（单一信源）

> 顺序 = 脚本 `__main__` 的实跑顺序，与终端里的 `【…】` / `[NN] …` 标题逐条对应。
> **新增分组时同时改这里**——组数别再往其它文档里抄一份数字（`.aidp/scripts/README.md`
> 只放指针、不写死组数：抄一次就漂一次）。
>
> 机器回检 = `check_count_claims.py`（分组数字）+ `test_guard_scripts.py` 的「tests/README 分组表行数」用例（表格行数）。
> 「覆盖」列为 `—` 的分组，标题即覆盖面。
>
> **★ 重排本表不要手工做**：跑 `python3 .aidp/scripts/tests/sync_group_table.py`——它按实跑顺序重建，「覆盖」列按标题原样保留、新增分组填 `—`；`--check` 只比对不写。

| # | 分组标题 | 覆盖 |
|---|---------|------|
| 1 | `README 共享范围策略` | — |
| 2 | `通知承诺守卫：运行根占位符与否定句` | — |
| 3 | `README 三档判定 + 扫描降噪` | — |
| 4 | `级联落点门` | — |
| 5 | `口径残留门` | — |
| 6 | `提交分类 · 业务语义词不误伤源码` | — |
| 7 | `发布基线 · 密码明文门覆盖面` | — |
| 8 | `发布基线 · 引导层同形与跨 profile 补齐` | 环境段副本与源码同形 + 跨 profile 缺项 + 运行时部署文件不漏收（约定 37.4-2） |
| 9 | `报告 na 结果态` | — |
| 10 | `约定 22 义务登记门` | — |
| 11 | `tick TARGET_VERSION 按命令分流` | — |
| 12 | `片数声明：路径归属 + 标识符不误取` | — |
| 13 | `SKILL 引用：assets 覆盖 + 安装态文件豁免` | — |
| 14 | `跨文件双写：整行片段` | — |
| 15 | `骨架表编号识别的两种形态` | — |
| 16 | `handback-check 自动触发点` | — |
| 17 | `tests/README 分组表行数` | — |
| 18 | `DEPLOY_MODE 的 PRD 兜底按版本取` | — |
| 19 | `研发执行计划 → Sprint 集合口径` | — |
| 20 | `实现偏离设计门` | — |
| 21 | `版本标识 · 继承 pom 透明化` | — |
| 22 | `台账终态门 --ledger-closed` | — |
| 23 | `全量设计 section 级前滚` | — |
| 24 | `SKILL 引用漂移门` | — |
| 25 | `autopilot 主干：转义 / 零写入方键 / 游标越权 / 冻结解冻` | — |
| 26 | `发布基线：布局探测 / 列注释误报 / 占位豁免作废 / build 补登记 / 版本改名` | — |
| 27 | `无人值守死锁 + 守卫旁路` | — |
| 28 | `SKILL doc_split 的 _ 前缀例外` | — |
| 29 | `链式调用免检变体 / SKILL 入参 / 尾段选版 / Stop hook / 分组计数` | — |
| 30 | `版本层字段 / 占位符 / 回落 / 枚举拆分` | — |
| 31 | `check_convention_dup 形态探测 + 双写检出` | **形态 A 分离型 / 形态 B 内联型都要真检** + 双写检出 + 跳过分类 |
| 32 | `check_version_identifier 版本标识对齐` | 漂移检出 / 归一化 / deny-list 后缀匹配 / 占位豁免 / pom 继承 / 依赖目录不下钻 |
| 33 | `baseline_edit run-state 推进判定 + current-version 选版` | run-state 状态机推进条件 + 当前版本选取 |
| 34 | `baseline_edit builds[] 寻址 + 切碎版本号护栏` | builds 数组按 build 号寻址 + 版本号被切碎的护栏 |
| 35 | `阶段完成判据 + 收尾义务清算` | autopilot 阶段完成判据 + 收尾义务是否被清算 |
| 36 | `通知门：build 口径计数 + 脚本自算期望集` | 里程碑通知按 build 计数、期望集由脚本自算而非人填 |
| 37 | `release_baseline_check 双轨部署基线 13 项机器门` | 约定 37 全量/增量基线的 13 项确定性校验 |
| 38 | `autopilot_stuck_check 既不失败也不推进的兜底熔断` | 7×24 空转（不报错也不前进）的熔断判据 |
| 39 | `ceremony-gate 台账：无 build 的卡可登记且被 check 认账` | 无 build 的里程碑通知也能登记并被闸门认账 |
| 40 | `notify 标题固定前缀：项目中文名称恒在` | — |
| 41 | `check_changelog_fix_scope 修复段准入判据` | — |
| 42 | `autopilot_tick_flags TARGET_VERSION 空目标可表达` | — |
| 43 | `Phase 2 跨 Bash 准发布门` | — |
| 44 | `check_version_identifier 多层反应堆 parent 同步` | — |
| 45 | `check_md_anchors 站内锚点死链` | 站内 `#锚点` 死链检出 |
| 46 | `check_ghost_flags 幽灵旗标 / 零误报` | 检出幽灵旗标 + 四类零误报（owner 判定 / 续行继承 / CSS 变量 / 假定义防护） |
| 47 | `check_loop_examples /loop 示例必带 --unattended` | — |
| 48 | `check_line_refs 硬编码行号引用` | 四种行号写法 + `L1-L3` 层级不误报 + 目标可解析性分组 |
| 49 | `check_shard_counts 分片自称片数 / 范围记法` | 片数少算检出 + 范围记法漏 `b` 分片检出 + 三类零误报（显式列出 / 序数「第 N 片」/ 跨命令同名前缀） |
| 50 | `check_sprint_numbering Sprint 编号跨版本 + 划分粒度` | 跨版本重号检出 + 同功能前后端被拆成两 Sprint 检出 |
| 51 | `tick flags：单 flag 解析 + 变量供给链` | 单 `--flag` 不再 argparse exit 2 + 登记变量必须有 set/回落/推导来源 |
| 52 | `骨架表 ↔ flow 分片 Step 覆盖` | 分片定义了 Step 但骨架表漏登记（= 定义了永不执行） |
| 53 | `跨文件长片段双写` | ≥150 字符逐字重复跨文件出现（改一处漏一处的漂移源） |
| 54 | `单一信源指针 + 分片标题风格` | 「单一信源 = X」指针指不到 + 同层级标题编号风格混用 |
| 55 | `WebMCP 启用判定 + 三项守卫` | 未启用必须彻底静默 + 按需安装闭环 + 判据归属 SKILL 的防回归断言 |
| 56 | `check_ui_fidelity R2/R3/R10 + 零误报` | 约定 39 三条确定性检查各自命中 + **每条配零误报反例**（颜色随值绑定 / 兄弟节点插值不算本标签内容 / 循环翻页捞全量 / 普通分页列表非导出）+ 豁免不串号 + R10 Critical 退出码 |
| 57 | `tick 供给链：动态兜底 / 关断旗标 / 回落键写入者` | 动态兜底档必须接进 `cmd_shell`；`--no-notify` 必须有生效路径；回落键须有真实写入者 |
| 58 | `check_upstream_call_log C1/C2/I1/I2/I3 + 零误报` | — |
| 59 | `check_skill_ref_freshness SKILL 编号引用新鲜度 + 零误报` | — |
| 60 | `tick 命名空间按命令隔离（两条 7×24 链路互不清空）` | — |
| 61 | `check_flow_bash_syntax 三类真错 + 零误报` | — |
| 62 | `check_chain_unattended G-CHAIN-1 棘轮` | — |
| 63 | `code_inventory 跨版本增量缓存` | — |
| 64 | `requirement_query 历史需求读时查询` | — |
| 65 | `archive_old_artifacts 老版本留仓归档` | — |
| 66 | `handback-check 中途交还控制权机器门` | — |
| 67 | `收尾门 3m 缺陷复验闭环` | — |
| 68 | `WebMCP 入口探测：白名单优先 + 全局扫描兜底` | — |
| 69 | `entry_mode build 级优先（版本级槽位互相覆盖的回归）` | — |
| 70 | `口述档位门有生产方 + 口径反转清算门` | — |
| 71 | `设计目标棘轮 + 实现名词体检` | — |
| 72 | `约定22 绕过反向判据 + 约定24 提交前门禁` | — |
| 73 | `文档编号连续性 + 检查脚本阳性对照骨架` | — |
| 74 | `yield 守卫棘轮 + HAS_WAKE_SOURCE 供给链` | — |
| 75 | `memory 整段被吞：确定性落点` | — |
| 76 | `约定 22 绕过检出：补「只改代码、册子零动」这一最常见形态` | — |
| 77 | `隐形漂移：内容变了但 git status 报 clean` | — |
| 78 | `失败处置五步：记账 → 判阈 → 冻结四件套 → 发 #4 → 让位` | — |
| 79 | `Mock 守卫策略按标记分流（两类目的相反，混用即出事）` | — |
| 80 | `收敛进脚本后，各门仍看得见` | — |
| 81 | `失败处置：--freeze-now / --extra / 枚举不可解析` | — |
| 82 | `CommonMark 围栏判定 + env/.env 键集新鲜度` | — |
| 83 | `收尾门 3p/3q 缺陷分流 + 上轮 block 复评` | — |
| 84 | `口径残留门 短形式词表 + 判决行` | — |
| 85 | `exec 报告继承 cases[]/testSummary` | — |
| 86 | `notify --section-file + 渲染冒烟检测面` | — |
| 87 | `设计目标三条形式落地的收口` | — |
| 88 | `环境降级：无 bash / 无 Git / SKILL 安装位（阴性 + 阳性成对）` | — |
| 89 | `--reset-* 旗标执行器` | — |
| 90 | `冻结字段写入契约` | — |
| 91 | `SKILL 阻断名单棘轮` | — |
| 92 | `术语一致性 + 约定 30 正文体检` | — |
| 93 | `台账多态识别 + 格式漂移告警` | — |
| 94 | `收尾门 3n 测试结果挂靠用例基线` | — |
| 95 | `子 Agent 派单契约（cascade_mode / dev_scale）` | — |
| 96 | `业务计数声明表全库回扫` | — |
| 97 | `约定 30 棘轮键：内容指纹而非行号` | — |
| 98 | `check_version_audit_landed 审计落地门` | — |

> ⚠️ **本表不是"要靠人记得改"的清单，也不写死分组数**——真值只能现算（写死必漂）。
> 两种打印形态（早期 `【…】` 与后加的 `[NN] …`）都算分组，上表已含**全部**分组、按实跑顺序排列。
> - **重排** → `python3 .aidp/scripts/tests/sync_group_table.py`（`--check` 只比对）；
> - **行数回检** → `test_guard_scripts.py` 的「tests/README 分组表行数」用例（拿现算真值比对）；
> - **数字回检** → `check_count_claims.py` 的「测试分组」类（两种形态一并统计）。


> 关联：生成端 `.aidp/scripts/emit-report.py`（`validate_payload`/`enrich_build_no`）、渲染端 `.aidp/templates/reports/*/assets/app.js`、闸门 `.aidp/scripts/autopilot-ceremony-gate.py`（3g 内容契约 + 3h 渲染冒烟，复用 `.aidp/scripts/report_render_smoke.js`）。三处同一套契约，示例文件是单一信源。
