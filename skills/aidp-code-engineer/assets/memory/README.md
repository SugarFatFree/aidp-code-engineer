# memory/ — AI 记忆系统（Memory Bank）

> AIDP 范式的 AI 记忆系统，解决 AI 编码 Agent（Claude Code / Codex / DeepSeek Harness）无跨会话记忆的问题。
> 完整规范见 [`docs/init/03_memory文件详细规范.md`](../docs/init/03_memory文件详细规范.md)。模板仓库 `.aidp/` 仅是维护源；下游运行契约位于 `{{AIDP_HOME}}/`（仅 Claude 为 `.claude`，有 Codex / DSH 为 `.agents`），脚本引用一律指向下游运行目录。

## 分层结构

### 项目级（单一真源，不隔离）

位于本目录根，跨版本跨用户共享：

| 文件 | 内容 | 写权限 | 更新时机 |
|------|------|--------|---------|
| `projectBrief.md` | L1 项目简介（北极星文件） | PM（需 Review） | 仅项目方向重大调整时 |
| `productContext.md` | L1 产品上下文 | PM | 需求变更时 |
| `systemPatterns.md` | L2 架构决策（ADR 累积，跨版本） | Architect（需 Review） | 每次重大技术决策 |
| `techContext.md` | L2 技术上下文 | Architect / Dev | 环境变更时 |
| `databaseBaseline.md` | L2 数据库基线（跨版本累积） | Architect | Sprint 关闭时 |

**项目级文件是跨版本的单一权威来源，不得分叉，不得按用户隔离。**

### 迭代级（按 {version}/{user} 隔离）

位于 `memory/{version}/{user}/` 子目录，每个开发者独立：

| 文件 | 内容 | 写权限 |
|------|------|--------|
| `activeContext.md` | L3 当前 Sprint 实时状态 | 该用户独占 |
| `progress.md` | L3 该用户在该版本的进度 | 该用户 |
| `sprints/sprint-{NNN}.md` | L4 Sprint 归档快照（只追加） | 该用户（仅创建） |

`activeContext`、`progress` 与根记忆当前状态只写 `ID / 状态 / 结果或阻塞 / 证据链接` 短行，不复制实现日志或验收正文。根记忆整体进度保留最近 2 个 Sprint 摘要，历史移交 `progress.md`；progress 的历史关闭行和归档链接必须保留，不以窗口限制删掉。未决问题一直保留到实际解决；归档篇幅仍按约定 9。

### 项目配置（人维护）

| 文件 | 内容 |
|------|------|
| `aidp-config.yaml` | 项目级开关与集成配置：项目标识 `project.name` / `name_cn`（英文编码 / 对外中文名）、项目性质 `project.visibility`（internal 凭据可入库 / public 敏感项写 `${ENV:示例值}` / null 未选择按 public 处理；**凭据写法的唯一开关**）、目标数据库方言 `project.sql_dialect`（可空通用键，null = 通用；SKILL 脚本 `--db` / `--sql-db` 目前只有 `dameng` 有专项规则：`dm` / `dameng` / `达梦*` 经 `aidp_config.py sql-db-flag` 映射为 `dameng` 才传，其余值不传；由用户在技术选型确认后记录，无人值守下达梦由技术边界判定在其为空时回写）、工作分支偏好 `development.branch_policy`（null 首次询问 / current 当前分支 / new 每个独立任务一次新分支；升级保留）、提交前门禁 `commit_gate`、里程碑通知 `notify`、CICD `cicd`（提供方 `provider`，默认 GitHub Actions + 环境→流水线映射 `pipelines`，另有 `max_retries` / `push_auto_deploy` / `push_deploy_min_wait_seconds`）、7×24 调度 `scheduler`（`dev_interval` / `test_interval` / `agent` / `stale_cycles` / `tick_max_seconds` / `exec`，`aidp_scheduler.py` 读取）、Stop 护栏 `stop_guard`、PreToolUse 入口护栏 `entry_guard.enabled` 与测试范围护栏 `test_guard.enabled`（均默认 true、互相独立；逃生舱文件分别为 `.entry-guard-off` / `.test-guard-off`）、脚手架版本 `scaffold`、autopilot 决策兜底 `autopilot_decisions`、可选执行策略 `execution_policy`（null = 默认实现 + 静态 + 相关单测；仅用户明确选择的项目策略才放宽，来源键由 Agent 记录、勿手填）、发布期版本标识对齐 `version_identifier`、增量配置门 `release.config_increment_gate`、部署 SQL 逐条验证 `deployment.sql_verify`、对象存储自动建桶 `object_storage`。团队共享、随 git 提交；⛔ 密钥只经环境变量引用，不明文入库 |

### 运行时状态文件（点号开头，项目级）

除上述 Markdown 记忆文件外，本目录还承载若干**命令运行时状态**（JSON），它们不是"记忆"、不供人工编辑，且**均由对应命令/脚本首次用到时才创建**（下表是**规范落点清单**，本仓按需生成、缺失不算缺陷）：

| 文件 | 内容 | 入库 | 写入方 |
|------|------|------|--------|
| `.sprint-autopilot-baseline.json` | ★ `/sprint-autopilot`（开发链路）与 `/sprint-aiauto-test`（测试链路）**共享的版本状态机 baseline**（项目级扁平 `versions.{V}` + `current_build` + 项目级运行时记录 `project_state`），用于定位两条链路的版本状态；测试范围及权限还须核验真实委派上下文和本版验收清单，历史版本/build 记录不构成测试授权 | ✅ 入库共享 | 两命令 |
| `.aidp/`（目录） | 本地运行态，路径单一信源 = `{{AIDP_HOME}}/scripts/aidp_paths.py`：里程碑通知台账、Stop 护栏计数 `stop-guard-count` 与放行留痕 `stop-guard-skips.jsonl`（滚动保留最近 50 条）、**本地告警台账 `alerts.jsonl`**（冻结 / 链路失联 / 通知未送达恒追加一行，无通知渠道时"停得响"靠它）、并发写锁 `locks/`（0 字节 `flock` 载体）、7×24 调度日志 `logs/`、memory 写前快照 `memory-snapshot/` | ❌ 已 gitignore（纯本地）| `aidp_paths.py` 各写方（`baseline_edit.py` / `notify.py` / `autopilot_fail_handle.py` / `agent_loop.sh` / `aidp_scheduler.py` / Stop hook 等）|
| `.aidp/id-alloc.jsonl` | 同工作区原子保留 C/BUG/REQ/Q/D/ADR 等编号；已分配未使用可留空洞，源文档与作用域共同核对重号 | ❌ 本地；新克隆从已有定义取高水位 | `alloc_id.py`，不手工追加 |
| `.aidp/test-ledger.jsonl` | 代码内容、显式输入、命令/范围/环境绑定的测试结果及独立审查快照；失效即重跑 | ❌ 本地；不作为跨机器通过凭证 | `test_ledger.py`，不手工填 PASS |
| `.autopilot-stop-guard-off` | Stop 护栏人工禁用逃生舱（存在即全程放行，⛔ 用完即删）| ❌ 已 gitignore | 人工创建 |
| `.entry-guard-off` | PreToolUse 入口护栏（改 `code/**` 前须已 resolve + 读 branch-policy）人工禁用逃生舱（存在即入口门放行，⛔ 用完即删；不影响测试范围门）| ❌ 已 gitignore | 人工创建 |
| `.test-guard-off` | 测试范围护栏（拦无参/全量测试与 `git stash`）人工禁用逃生舱（存在即测试门放行，⛔ 用完即删；不影响入口门）| ❌ 已 gitignore | 人工创建 |
| `.pretool-guard-off` | 旧版逃生舱，保守兼容为**仅关闭入口门**；迁移改用 `.entry-guard-off` 后删除 | ❌ 已 gitignore | 人工创建 |
| `.aidp/branch-policy-read.json` | 「已读取 branch-policy」标记（`aidp_config.py branch-policy` 落盘，含时间戳与取值），供 `entry_gate.py` 校验 | ❌ 本地运行态 | `aidp_config.py branch-policy` |
| `.sprint-autopilot-credentials.json` | 测试账号（明文敏感）| ❌ 已 gitignore + `chmod 600` | `/sprint-aiauto-test` Phase 0.4「测试账号加载」（`flows/sprint-aiauto-test/phase-0-7.md`）—— ⛔ 不是 `/sprint-autopilot`：其 `phase-0-8.md` 明写「不在本命令收集」 |
| `_facts/code-inventory.json` | 代码事实增量缓存（API 端点 / 数据库表 / 前端路由 / 页面 / 配置，sha 比对刷新）| ❌ 已 gitignore（可由代码重建，无需入库）| `{{AIDP_HOME}}/scripts/code_inventory.py` |
| （无落盘台账） | 跨版本需求检索走**读时查询**：`requirement_query.py search` 现读现搜各版研发需求正文、`supersessions` 聚合各版 `98_语义变更与需求作废.json` | — 无产物、不入库 | `{{AIDP_HOME}}/scripts/requirement_query.py` |

> ⛔ **并发写铁律**：`.sprint-autopilot-baseline.json` 由**两条 `/loop` 并发读写**（开发链路 10m tick + 测试链路 5m tick），**任何写入必须经 `python3 {{AIDP_HOME}}/scripts/baseline_edit.py`（`memory/.aidp/locks/` 下加锁 + 锁内重读 + 原子替换）**——严禁直接 `Write` / `jq > file` / 手工编辑该 JSON，否则会丢写、互相覆盖版本状态。读取可直接读。

## 目录结构

```
memory/
├── README.md                （本文件）
├── aidp-config.yaml         （项目配置·人维护·入库共享）
├── projectBrief.md          （项目级）
├── productContext.md        （项目级）
├── systemPatterns.md        （项目级）
├── techContext.md           （项目级）
├── databaseBaseline.md      （项目级）
├── .sprint-autopilot-baseline.json       （运行时状态·入库共享）
├── .aidp/                  （本地运行态·已 gitignore，路径单一信源 = aidp_paths.py）
│   └── locks/              （并发写锁载体，如 baseline json 的 flock，0 字节）
├── _facts/                  （机器可读事实清单，由命令自动维护）
│   └── code-inventory.json
└── {version}/               （版本目录，如 V1.0.0/）
    └── {user}/              （开发者目录，取 git config user.name）
        ├── activeContext.md
        ├── progress.md
        └── sprints/         （Sprint 归档）
```

> ℹ️ **迭代级 memory 文件按需生成、不预建**：`{version}/{user}/` 下脚手架只铺目录骨架——`activeContext.md` 与 `progress.md` 由 `/sprint-start`、`/memory-sync` **首次运行时自动创建**（不预置空文件，避免空占位被误读成"已有状态"）。`sprints/sprint-{NNN}.md` 则由 `/sprint-close` 归档时写入。

## 会话启动读取顺序

```
先定执行身份（light / formal）。每次读：
  1. AGENTS.md → 项目概况和当前状态
仅 formal Sprint 读（light 只读本任务相关，不认领 Sprint）：
  2. memory/{version}/{user}/activeContext.md     → 当前 Sprint 状态
  3. memory/{version}/{user}/progress.md          → 该视角下的进度

按需读取：
  4. memory/systemPatterns.md     → 做技术决策前必读（项目级）
  5. memory/databaseBaseline.md   → ★ 做数据库设计前必读（防重复建表）
  6. memory/techContext.md        → 搭建/修改开发环境前必读
  7. memory/productContext.md     → 做需求分析前必读
  8. memory/projectBrief.md       → 了解项目背景时读取
```

## 禁忌

- ❌ 不得将 ADR 或数据库基线放进 `{version}/{user}/` 子目录
- ❌ 不得修改其他用户的迭代级 memory 文件
- ❌ 不得在未 `/sprint-close` 时直接修改 `sprints/` 下的归档文件
- ❌ 不得跨版本复制 activeContext（每个版本独立维护）

## 相关文档

- [`docs/init/03_memory文件详细规范.md`](../docs/init/03_memory文件详细规范.md) — 文件模板与规范
- [`docs/init/06_版本与用户目录约定.md`](../docs/init/06_版本与用户目录约定.md) — 路径规则权威来源
- [`docs/init/04_agents详细规范.md`](../docs/init/04_agents详细规范.md) — Agent 写权限分工
