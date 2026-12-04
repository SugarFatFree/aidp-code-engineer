# AIDP 项目配置（**人维护**，团队共享、随 git 提交）
#
# 这是你可以直接改的那一份。程序写的运行时状态在
# memory/.sprint-autopilot-baseline.json —— 那份别手动动，会被下一轮覆盖。
#
# 改完无需重启任何东西，下一次命令运行即生效。
# 例外：scheduler.dev_interval / test_interval（调度周期）已写进操作系统定时任务，改后须重跑
# aidp_scheduler.py install 才生效（watchdog / status 优先读上次安装快照）。

project:
  # 项目标识。name = 英文应用编码（默认 git 仓库目录名）；name_cn = 对外中文名称，
  # 里程碑通知标题、OpenAPI 文档标题、子项目默认命名取它（缺省回退 name → git 仓库名）。
  name: {{project}}
  name_cn: "{{project_cn}}"
  # 目标数据库方言（可空）。由用户确认后记录，不从代码推断；null = 通用。
  # aidp_config.py sql-db-flag 默认只供标识符门，dm / dameng / 达梦* → dameng，其余不传。
  # --consumer portability 供普通 SQL 门，另识别 mysql / postgresql（pg）/ oracle 及版本后缀。
  # 无人值守达梦可由技术边界回写（仅本键为空时）；其它方言沿已确认声明传给 SKILL。
  sql_dialect: null
  # 项目性质（凭据写法的唯一开关，约定 37.4-7）：
  #   internal = 团队内闭源项目：所有凭据（含数据库口令、令牌）允许带入提交，全量基线写真实值，
  #              release_baseline_check 的「密码明文」降为 INFO 并标注项目性质=内部；
  #   public   = 公共开源项目（未选择时按此处理）：敏感项一律写成 `${ENV_NAME:示例值}`，字面真实口令判 ERROR；
  #   null     = 尚未选择：按 public 处理并在检查报告里提示待选择（无人值守无法询问时同此，做法同 development.branch_policy）。
  # 由 init / migrate / upgrade 向用户询问一次后写入（脚手架 --visibility），也可
  # `aidp_config.py set project.visibility internal|public`；读取走 `aidp_config.py visibility`。
  # 只影响凭据写法：自有系统标识（园区 ID / 地址 / 端口 / context-path 等）无论哪种性质都写基线环境真实值（约定 37.4-7）。
  # 明确需要脱敏的展示值按 rules/code.md 40.6：真实头部 + 固定 **** + 真实尾部；禁整值隐藏、不显示、假数据。
  # 短值/缺失态按该条处理，展示掩码不回写配置原值，也不改变 internal 凭据可提交策略。
  visibility: null

development:
  # 首次修改需求或修复漏洞前由用户选择，之后在本项目沿用。
  # null = 尚未选择；current = 直接在当前分支修改；new = 每次独立任务新建分支。
  # 只记录开发偏好，不创建分支，也不替代部署源对齐或版本发布规则。
  branch_policy: null

# 可选执行策略；null 表示普通开发/修复默认实现、必要静态检查及本任务相关单测。
# 额外动作仅采纳明确用户选择的 project-policy 来源，不迁移旧模板自动开关。
# 来源键 authorization_source 由 Agent 在用户明确选择后记录，不要自行手填；形如：
#   execution_policy: {authorization_source: {kind: project-policy, user_selected: true, request_id: <请求标识>, text: <用户原话>}}
# 执行预算（execution_policy.execution_budget，可选；省略 = 按项目规模自适应的默认值）：
#   并发硬限  agents / processes        = 同时运行的上限，父任务/子 Agent 共用同一并发池，满额排队
#   总量软限  scanned_files / elapsed_seconds = 默认只预警并按「缩小范围→用缓存→减少重复取证→才请用户决策」降级，不停止
#   固定硬限  selected_tests / retries   = 始终阻断
# 此处显式写入的值一律视为硬上限（旧配置同样，不会被静默放宽或降为软限）；autopilot 无人值守链路与部署/推送等高风险动作按硬限处理。
# 放宽额度不等于业务授权：不会授予全量回归、启动服务、扩大写集或部署。预算分类查看：execution_policy.py budget-report。
execution_policy: null

commit_gate:
  # 提交前门禁总开关（约定 24：每次 git commit 前跑 {{AIDP_HOME}}/scripts/commit_gate.py）。
  # 关掉之后：不再检查台账积压 / CICD 推送欠账。
  enabled: true

notify:
  # 里程碑通知总开关（约定 32：{{AIDP_HOME}}/scripts/notify.py）。
  # 未开启或未配置任何渠道时，播报节点静默跳过，不阻断链路。
  enabled: false
  # 一个渠道失败时是否尝试下一个
  fallback: true
  # autopilot 启动时是否发 #0a「渠道已连通」通知（默认不发，避免噪音）
  channel_ready_card: false
  # 渠道按顺序尝试，成功即停。⛔ webhook 地址 / 密钥只经环境变量引用，不明文入库。
  channels: []
  # 例：
  #   - {type: feishu, webhook_env: AIDP_FEISHU_WEBHOOK, secret_env: AIDP_FEISHU_SECRET}
  #   - {type: dingtalk, webhook_env: AIDP_DINGTALK_WEBHOOK, secret_env: AIDP_DINGTALK_SECRET}
  #   - {type: wecom, webhook_env: AIDP_WECOM_WEBHOOK}
  #   - {type: lark-cli, chat_id: "<chat id>"}
  #   - {type: command, command: "<读 stdin JSON 的发送命令>"}

cicd:
  # CICD 提供方（约定 31.5）：github-actions（默认）/ gitlab-ci / jenkins / command / none。
  provider: github-actions
  # 兼容旧键（默认值 false，不表达禁令）：单独设 true 或 false 都不改变行为（旧布尔不是授权，是否触发以当次 deploy 授权为准）。
  # 只有同时存在用户明确选择的禁用来源 auto_trigger_source（kind: project-policy，结构同
  # execution_policy.authorization_source，由 Agent 在用户明确要求禁止自动触发后记录，不要手填）
  # 且 auto_trigger: false，才拦截自动触发 / 重试。
  auto_trigger: false
  max_retries: 3
  # 部署环境 → 流水线标识。github-actions = workflow 文件名；gitlab-ci = 分支名（可留空）；
  # jenkins = Job 路径；command = 原样代入命令模板的 {pipeline}。例：{test: deploy-test.yml}
  pipelines: {}
  # 各提供方专属参数（只填所选那个）。⛔ 令牌 / 密码只写环境变量名。
  # gitlab-ci: {url: https://gitlab.com, project: group/name, token_env: AIDP_GITLAB_TOKEN}
  # jenkins:   {url: https://jenkins.example.com, user_env: AIDP_JENKINS_USER, token_env: AIDP_JENKINS_TOKEN}
  # command:   {list: "...", view: "...", trigger: "...", retry: "...", check: "..."}
  # ★ 本项目「推送即自动部署」吗（约定 31.5）：true = 推送本身就是触发，⛔ 不再主动触发流水线。
  # 只记事实、不改 CICD 配置。由 `{{AIDP_HOME}}/scripts/aidp_state.py cicd-push-autodeploy-yes|-no` 写。
  push_auto_deploy: false
  # 推送即自动部署时，推送后最短等待秒数：等满仍取不到流水线状态 → cicd_watch.py 返回 rc=4
  # （降级放行就绪探针），⛔ 不冻结。防的是「流水线无法被单独触发 + 平台取不到状态」时链路被误冻
  # 且无恢复路径 —— 那种项目里主动触发恒失败，按失败熔断等于永不放行。
  push_deploy_min_wait_seconds: 300

stop_guard:
  # autopilot Stop 护栏（防止无人值守链路在未收口时静默停下）。
  # 关掉 = 临时逃生舱：护栏误报把你挡住时用，⛔ 排除故障后记得改回 true。
  enabled: true

entry_guard:
  # 只控制入口门：Edit 与常见 Bash 写 code/** 前，须绑定本任务 resolve、读取 branch-policy 且目标在 write_set 内。
  # 临时关闭：touch memory/.entry-guard-off；旧 .pretool-guard-off 仅兼容为入口关闭，迁移后删除旧文件。
  # 关闭本门不影响 test_guard；故障排除后恢复 true 并删除相应逃生文件。
  enabled: true

test_guard:
  # 独立控制测试范围门：无参/目录/越界测试与 git stash；默认开启。
  # 临时关闭：touch memory/.test-guard-off；不影响 entry_guard。
  enabled: true

version_identifier:
  # 「发布版本 ↔ 代码内自报版本」对齐检查（{{AIDP_HOME}}/scripts/check_version_identifier.py，/version 规划期与发布期调用）
  # 的项目级声明。三项都是列表，缺省 [] = 不豁免、不追加；与仓库根 .aidp-version-ignore、--exclude 合并生效。
  # 默认档只自动改构建描述符（pom.xml / package.json …）；代码常量与 application.yml 只告警（可能影响外部契约）。
  # exempt_paths：不是本应用自报版本的文件 / 目录 glob（相对仓库根），如 vendored 的第三方工程。例：[code/backend/third-party-lib]
  exempt_paths: []
  # exempt_names：精确常量名豁免（不区分大小写），该名的赋值与发布版本无关。例：[RULE_VERSION]
  exempt_names: []
  # extra_names：额外按「制品版本」对待的名字（默认只认大写 *_VERSION 常量）。例：[ruleVersion, rule_version]
  # 规则版本 / 协议版本通常独立演进，故默认不检出；确需随发布同步才在此声明，且只在 --apply-scope all 下写回。
  extra_names: []

release:
  # 配置增量检查强度（release_baseline_check 的「增量同名文件」「增量键级一致」两项，约定 37.5）：
  #   warn  = 缺省：增量轨缺少同名增量文件、或增量文件键集 / 清单与上一版全量的键级 diff 不一致 → WARN（提示，不挡发布）；
  #   error = 显式开启：同样的问题判 ERROR，本版基线不可放行。
  # 首个版本（无更早版本）不检查。地址类键的内外网标注 / 文件头说明 / 文档与注释重复三类检查恒为 WARN，不受本键影响。
  # 读取走 `aidp_config.py config-increment-gate`（唯一读取点）；改值：`aidp_config.py set release.config_increment_gate warn|error`。
  config_increment_gate: warn

deployment:
  # 部署 SQL 逐条验证（约定 37.3-13；`sql_verify.py run`）。
  sql_verify:
    # ⛔ 这是约定 37「全程只读」的明确例外：开启后会向「参照库」真实逐条执行部署 SQL（DML 执行后回滚，DDL 随库自动提交）。
    # 所以缺省 false；开启还须下面有用户授权记录，二者缺一就按「未执行（部署前须验证）」处理。
    # 后果：未开启 / 未授权时建表说明只能写「未执行」，方言不支持的写法（如 DM8 的 DROP CONSTRAINT IF EXISTS）要到部署现场才暴露。
    # 连接信息只读环境变量 AIDP_SQL_VERIFY_DRIVER（DB-API 模块名）与 AIDP_SQL_VERIFY_CONNECT（connect 参数 JSON），
    # 不进本配置；只能指向用户授权的参照库，不得指向生产库。读取走 `aidp_config.py sql-verify`（唯一读取点）；
    # 改值：`aidp_config.py set deployment.sql_verify.enabled true|false`。
    # 配置就绪后仍须 sql_verify.py authorize 绑定任务 revision、参照库与单轨脚本哈希；配置记录本身不授权执行。
    enabled: false
    # 用户明确授权参照库后由 Agent 记录（`aidp_config.py sql-verify-authorize --request-id <请求标识> --text <用户原话>`），
    # 不要手填；结构同 execution_policy.authorization_source（kind: project-policy）。
    authorization_source: null

object_storage:
  # 对象存储写入前默认确认桶存在，缺失时创建并缓存确认结果；只建桶、不改策略，默认私有。
  # false = 用户关闭自动建桶，代码与文档的相关提示降为 INFO；读取走 aidp_config.py object-storage。
  # 未配置 / null 默认 true；非法值标 invalid 并按 true 处理。改值：aidp_config.py set object_storage.auto_create_bucket true|false。
  auto_create_bucket: true

scheduler:
  # 7×24 操作系统调度（python3 {{AIDP_HOME}}/scripts/aidp_scheduler.py install）：
  # 开发、测试链路各一个用户级定时任务，另装独立 watchdog 巡检（默认 5m）；两链路互不阻塞。
  dev_interval: 10m
  test_interval: 5m
  # 执行 Agent：auto（按 agent_env.py detect）/ claude / codex / dsh
  agent: auto
  # 任一链路连续多少个周期无心跳即本地告警（memory/.aidp/alerts.jsonl）+ 里程碑通知
  stale_cycles: 3
  # 单轮 tick 的硬上限（秒）。⛔ 它防的是最安静的一种故障：Agent 进程挂死 → 互斥锁被永久
  # 持有 → 之后每次调度都「上一轮仍在运行，跳过」→ watchdog 永远判 running → 零告警停摆。
  # agent_loop.sh 用它给 tick 套 timeout（环境变量 AIDP_TICK_MAX_SECONDS 优先，默认 7200）；
  # watchdog 用 max(stale 阈值, 本值 + 180s 收尾宽限, 1h) 作「持锁超期 = 挂死」的判据（环境变量覆盖后同样生效）。
  # 0 = 不设上限（不推荐）。
  tick_max_seconds: 7200
  # 各 Agent 的非交互执行命令模板（{prompt} 为占位符）；留空用内置默认。
  # ⛔ 内置默认之外的 CLI 写法请按所用 Agent 当前版本的官方文档自行确认。
  exec: {}
  # 例：exec: {codex: "codex exec --sandbox workspace-write {prompt}"}

scaffold:
  # 本项目上次同步到的脚手架版本号。**由 aidp-code-engineer 脚手架写入，人别改**——
  # 改小会触发不必要的全量覆盖，改大会让真正的升级被跳过。
  version: null
  # 升级中途留下的待消费语义改写队列；非 null 表示**上一轮升级尚未真正交付**。
  pending: null

# autopilot 决策兜底（★ 权威是本版 PRD frontmatter 的 autopilot_decisions 段，
# 本段仅在 PRD 未声明时生效；全项目一份、无版本维度）。
autopilot_decisions: {}
