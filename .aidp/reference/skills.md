# SKILL 用途速查

> AIDP 查阅型资料分片（非 @import、不常驻、按需 Read）；总纲见项目记忆文件 `AGENTS.md`的同名段。

## 本项目使用的 Skills

> 按约定 21，下表只给**一句话用途 + 被谁调用**；各 SKILL 的维度/原则/检查细则是单一信源，详见对应 `SKILL.md`，不在此复述。模板 `.aidp` 中的 skills 仅用于维护；下游公共 SKILL 的**契约真源与调用位同址** = `各 Agent 的运行根/skills/`（`.claude/skills/` 或 `.agents/skills/`）——运行根降层后不再有「真源一处、入口另一处」两层。<!-- runtime-path-ignore: 适配位对照，必须逐字写出各 Agent 的目录 -->

### 本项目自带的 Skills（`{{AIDP_HOME}}/skills/`；**可改性以约定 16 为准**——仅 `bugfix` 为模板仓库自有；其余 6 个同步自上游、模板仓库只读，缺陷转上游；下游项目内均不应直接改）

| Skill | 用途 | 被谁调用 |
|-------|------|---------|
| `ux-logic-extractor` | PRD 研发需求生成（模式 A 逆向 / B 融合）| `/sprint-requirements`（累进经 `--supplement` / `--ledger-cascade` 同一入口）|
| `dev-logic-architect` | 详细设计 / 接口 / 数据库生成 | `/sprint-design`（累进同上）；开发期预检直调其脚本见 `/sprint-dev` |
| `dev-execution-planner` | 研发执行计划生成 | `/sprint-plan`（累进同上）|
| `dev-manual-testcase` ★ | 研发自测方案 + 人工自测用例生成（AI 浏览器自动化推荐 chrome-devtools-mcp）| `/sprint-selftest`（版本规划期研发自测唯一生产入口，`/version` Step 2.4.3.5 调）+ `/sprint-test` 预判断/用例补跑（**走 `/sprint-selftest`，⛔ 不直调 SKILL**）+ 累进 L4 增量与级联（走 `/sprint-selftest --supplement` / `--ledger-cascade`）|
| `auto-test-runner` ★ | 端无关自动化测试执行器（分模块批量 / 执行模式分级 / 感知-执行-校验-决策闭环 / 断点续跑 / 固定报告结构；驱动可插拔 Web·小程序·APP·桌面，消费 `dev-manual-testcase` 标准用例）| `/sprint-aiauto-test` Phase 2 委派执行内核（命令只做环境准备 + 运行时错误升级 + 报告 finalize + 里程碑通知，执行方法论不复述）|
| `code-verification-loop` | 代码验收循环（多维度核验，维度清单以 SKILL.md 为单一信源；`mode=verify-only` 仅验收）| `/sprint-test`（仅验收模式）；开发期预检直调其脚本：`/sprint-dev`、Frontend/Backend Agent |
| `bugfix` | Bug 修复流程 | `/sprint-bugfix` |

### 脚手架 Skill（与公共 SKILL **同住** `{{AIDP_HOME}}/skills/`，但⛔ 不在上表那张契约位表里）

> 它是**安装器**，不是下发契约的一部分：被 `scaffold_lib.py::RUNTIME_EXCLUDES` 排除出运行包、
> 不进 `.aidp-runtime.json` 受管清单，由安装器自己单独装与刷新。
> ⚠️ **区别在「归不归运行包管」，不在路径**——运行根降层后它与公共 SKILL 物理同址，别再按目录去分它们。
> **故不参与「Skills 表 ↔ 契约 SKILL」双向对账**——把它算进那张表会恒报「注册了但不在受管清单里」。
> 真值表见 `check_skill_ref_drift.py --json` 的 `skills` 字段，该字段用 `location`（`contract` / `sibling`）
> 区分两类归属，对账时只取 `contract`。

| Skill | 用途 | 安装位 | 被谁调用 |
|-------|------|--------|---------|
| `aidp-code-engineer` | 项目 AIDP 范式脚手架（init/migrate/upgrade）| `{{AIDP_HOME}}/skills/`（`sibling`）| 按需手动 |

> **项目自研（要交付下游 Agent 的）技能**不在此表——它们属项目自有、不进下发受管清单；源码位置与版本化发布包约定见 `{{AIDP_HOME}}/reference/项目自研技能约定.md`（源码 `code/skills/<skill-id>/`，按需打包到 `code/skills/release/`）。

### 配套脚本（非 skill）

| 脚本 | 用途 | 被谁调用 |
|-------|------|---------|
| `{{AIDP_HOME}}/scripts/notify.py` ★ | 里程碑通知发送（`--auto` 按 `memory/aidp-config.yaml` 的 `notify.channels` 依次尝试飞书 webhook / lark-cli / 钉钉 / 企业微信 / 自定义命令，成功即停；未配置渠道退出码 3 = 静默跳过；单一信源见约定 32）| `/sprint-autopilot` + `/sprint-aiauto-test` 里程碑通知 |
| `{{AIDP_HOME}}/scripts/emit-report.py` | AI 执行 / 测试报告确定性产出器（`--kind exec|test`；`verify-reports` 批量契约校验）。⚠️ **它是脚本、不是 SKILL**——散文里「经 `emit-report` 写台账」这类写法带连字符，形似 skill 名，必须靠本表作减项才不会被当成未登记 SKILL 报出来 | `/sprint-dev`、`/sprint-aiauto-test`、`/sprint-autopilot` 报告落盘 |
| `{{AIDP_HOME}}/scripts/cicd_watch.py` | CICD 流水线监听与触发 / 重试（`--mode` watch / detect / poll / trigger / retry；平台 = `cicd.provider`，默认 GitHub Actions，适配层 `cicd_providers.py`；单一信源见约定 31.5）| `/sprint-autopilot` 部署阶段、链外 push 后监听 |

### 随仓库分发的插件

| 名称 | 用途 | 安装 |
|------|------|------|
| `chrome-devtools-mcp`（插件） | 浏览器实测驱动 MCP + 6 份配套调试 SKILL（`/sprint-aiauto-test`、`dev-manual-testcase` 推荐）| 随仓库分发于 `各 Agent 的运行根/plugins/chrome-devtools-mcp/`（Apache-2.0）：Claude Code 使用 `.claude/plugins/` 完整项目插件（工具名 `mcp__plugin_chrome-devtools-mcp_chrome-devtools__*`）；Codex / DeepSeek Harness 共用 `.agents/skills/chrome-devtools-mcp/skills/`，MCP 分别写入 `.codex/config.toml` / `.dsh/mcp.json` |<!-- runtime-path-ignore: 适配位对照，必须逐字写出各 Agent 的目录 -->

### Superpowers 插件 Skills（★ 全局内置插件，非项目 vendored）

调用前把项目已选 `development.branch_policy` 与本任务 `task_branch` 传给执行方；外部技能不得自行新建工作分支或 worktree。`current` 是用户已明确允许在当前分支（包括 main/master）修改；`new` 也只由主流程创建一次，嵌套技能沿用。未选择时由主流程按 `agent-tools.md` 首次询问，不让每个技能分别问或替用户决定。

> 📍 **安装位置在【用户级全局】，不在项目里**——Claude Code 下来自 `claude-plugins-official` 市场，
> 落点 `~/.claude/plugins/cache/claude-plugins-official/superpowers`；其他 Agent 未装时按下表回落。
>
> ⚠️ **不能据「项目 `.claude/plugins/` 里没有」判它未安装**：项目级 `.claude/plugins/` 与项目<!-- runtime-path-ignore: 适配位对照，必须逐字写出各 Agent 的目录 -->
> `settings.json` 的 `enabledPlugins` **本来就不会列全局插件**。
> **要判可用性就直接看 Skill 工具的可用清单**，那才是运行时事实。

| Skill | 用途 | 被谁调用 | 未装时的回落 |
|-------|------|---------|---------|
| `superpowers:test-driven-development` | TDD 开发方法 | `/sprint-dev`（`/sprint-full` 经其调用）| 手工守 TDD 纪律：先写测试再写实现 |
| `superpowers:subagent-driven-development` | 按 Task 串行实现及两阶段审查 | AIDP 并行节点不调用；由 `/sprint-dev` 按写集隔离直接派发 | 无子 Agent 能力时按同一计划串行实现与审查 |
| `superpowers:systematic-debugging` | 系统化调试 | `bugfix` SKILL 根因定位（经 `/sprint-bugfix`）| 按 `bugfix` SKILL Step 3 手工定位：复现 → 根因 → 最小修复 → 回归 |
| `superpowers:verification-before-completion` | 完成前验证 | `/sprint-dev`、`/sprint-test`、`/sprint-batch`、`/sprint-bugfix` 方式 B | 走该命令自身的输出前硬门 |

> **外部市场可选 Skills**（非自带，未装则跳过）：如 `api-tester`（Spring Boot 后端接口测试）等；当前没有命令调用它（`/sprint-test` 明确不调用、不发在线测试请求），命令端若将来接入须以"可选/且可用"保护，缺失即跳过。

### light/formal 能力复用边界

执行身份由 AIDP 调用层的 `entry_context.py` 固定；普通自然语言默认 light，复用命令、角色或 CVL 适用能力不升级为 Sprint。light 的范围、真实审查与完成门见 `{{AIDP_HOME}}/flows/sprint-dev/light-context.md`，报告是任务目录机器 JSON，不要求契约卡或 docs Markdown。formal 的契约、完整 CVL 和 Sprint 归档门保持。

依赖 SKILL 正文与方法论保持原样。调用层只选适用能力、提供本次范围/实际基线与输出位置；不虚构 SKILL 的 light/delta 参数，不用测试 PASS 代替质量审查，也不复制一套上游步骤。依赖要求完整正式输入而 light 不具备时，复用已有角色和可独立执行的检查能力，缺项如实记录，不为迎合依赖强造 Sprint 文档。

### bugfix SKILL 调用约定（light / formal 共用，各调用方只引用本节）

- **范围**：formal 参数 = 调用方给定的 `sprint-{NNN}` / 文件名，范围上限 = 本次核实的 BUG 清单（BUG ID + 来源回链）。light/evidence-only 传父 `execution_context`、明确 `failures` 清单及可核查 evidence（测试失败含 run_id/节点）、父 write_set/acceptance；不为调用建 docs/bugfix 条目、不读取历史 Sprint 状态。字段与缺口处理按 SKILL「light + evidence-only 输入」。⛔ 空参数不等于全扫：既无参数又无清单时，交互式先澄清目标，编排 / 无人值守返回缺口「缺少修复范围」，不猜修复目标。
- **`report_mode`**：light 日常任务传 `report_mode=evidence-only`（不写 `bugfix-*-report.md`，根因 / 证据取其结构化返回写原 execution context 机器 JSON）；formal Sprint 保留默认 `file`（SKILL 报告即根因 / 证据权威落点，沿用原规格与归档）。两种模式修复范围都只由清单决定。
- **light 证据回写**：调用方用 `execution_policy.py record-outcome --action implement --status <真实状态> --input-hash <实际输入hash> --evidence-json <结构化结果>`（并传 root/execution-context）写回当前任务机器 JSON；failure 清单、根因及复验引用保持可追溯，不直接编辑授权字段、不建 Markdown。相关测试仍由父任务既有测试链核验；SKILL 的「已修复」不能替代测试 PASS。
- 根因方法论（含 `superpowers:systematic-debugging`）与修复流程归 SKILL 单一信源，调用方不复述、不另行调用。

### 编号与执行证据的调用层协议

凡调用 SKILL 生成 C / BUG / REQ / Q / D / ADR 等新条目，调用方先用 `python3 {{AIDP_HOME}}/scripts/alloc_id.py --kind REQ --count 5 --owner docs --version {version} --scope requirements --prefix REQ-{version}` 预留实际所需号段，将 `ids`、作用域与既有定义表交执行方；不足时再次分配，不从最大号猜号、不把同段给不同任务。已有编号不改，同事件跨族同号视为关联而非重号，空洞不补齐。上游只支持自行编号时在独占工作单中生成，落正式文档前由编排者按预留映射一次性改写定义与引用并检查，不让未映射草稿并发写入正式册。

测试复用由调用方的 `test_ledger.py` 执行真实测试命令并保存 PASS 证据；它不替代 SKILL 的语义质量检查，不提供虚构的 SKILL 缓存或 delta 参数。依赖 SKILL 的正文保持来源原样；单独使用这些 SKILL 时仍按其自身契约执行。
