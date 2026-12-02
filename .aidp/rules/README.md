# {{AIDP_HOME}}/rules/ — 路径限定规则（Path-Scoped Rules）

> ⚠️ **路径触发自动加载只在 Claude Code 下成立**：Codex / DeepSeek Harness 无对应机制（`agent_sync.py` 不为 rules 生成加载器或指针），须在编辑匹配路径的代码前**显式 Read** 对应规则文件，映射表见 `{{AIDP_HOME}}/reference/agent-tools.md`「rules 路径限定加载：仅 Claude Code 原生成立」。
>
> 本目录承载 AIDP **代码向核心约定的详规**。每个 `*.md` 文件顶部用 YAML frontmatter 声明 `paths:` glob；**当 Claude Code 编辑的文件路径匹配任一 glob 时，该规则文件全文才进入上下文，不匹配则完全不加载**——把"只在写某类代码时才需要的规则"从每会话常驻的项目记忆文件（AGENTS.md / CLAUDE.md）里挪出来，既不丢功能又省常驻上下文。

## 文件与承载约定

| 文件 | `paths`（含历史目录命名兼容） | 承载的核心约定详规 |
|------|------|------|
| `frontend.md` | `code/frontend/**`、`code/web/**`、`web/**` | 约定 4（UI 优先级：视觉+内容+操作逻辑三层对齐 / 字段裁剪三件套 / 设计令牌 / L1·L2 分级 / 叶子组件白名单 / 图标语义化 + <!-- singlesource-scope: R1六类 -->**约定 39 R1「原型内容基线六类结构」单一信源**） + **约定 20 前端特例：UI 组件公共化**（视觉单元第二次出现即抽 / 技术债两必填字段 / 整族+全参数化 / `SYNC-WITH` / 样式编译等价性对照）|
| `backend.md` | `code/backend/**`、`code/server/**`、`server/**` | 约定 27（配置中心动态配置热刷新） + **客户端可选能力开关的服务端一侧**（客户端应用 MCP 的 L2 层，Web/小程序/移动/桌面同款：挂既有配置接口、运行时可变、默认关；未启用即不适用） + 后端 DI 依赖可解析性静态检查（`code-verification-loop` 维度 6 门控的动机与判定口径详规） + **约定 40 实现侧**（上游调用日志的挂载点表 + 「挂了拦截器业务侧读不到响应体」的坑 + 拦截器抵扣边界） |
| `code.md` | `code/**`、`web/**`、`server/**` | 约定 17 注释 / 18 目录 / 19 README / 20 复杂度 / 23 DB 约束 **+ 其姊妹条「错误契约与失败可见性 + fail-closed + 上游契约权威」** / 26 Mock / 28 组件复用 / 29 死代码 / 35 运行时验证纪律（含测试范围机器强制、已知失败基线、后台跑测试写法、两条易碎测试约定） / **39 通用还原度规则集（R1–R13）** / **40 上游/第三方接口调用日志** |

## ★ 按需安装的可选规则（默认不在本目录）

除上表三份**恒在**的规则外，还有一类**可选规则**：它们描述绝大多数项目不启用的能力，
**默认存放在 `{{AIDP_HOME}}/templates/optional-rules/`（不被本目录的加载机制扫描），启用后才安装进来**。

| 可选规则 | 模板位 | 安装命令 | 承载内容 |
|------|------|------|------|
| `client-mcp.md` | `{{AIDP_HOME}}/templates/optional-rules/client-mcp.md` | `python3 {{AIDP_HOME}}/scripts/check_client_mcp.py --version "{version}" --install-rule` | **跨端**（小程序 / 移动 / 桌面）客户端应用 MCP 业务能力：端无关的声明 / 工具契约 / 身份与权限 / 写确认 / 审计与调用证据（⛔ 不套浏览器运行前提）|
| `webmcp.md` | `{{AIDP_HOME}}/templates/optional-rules/webmcp.md` | `python3 {{AIDP_HOME}}/scripts/check_webmcp.py --version "{version}" --install-rule` | 同一能力的 **Web 端实现**：secure context 运行前提 / 三层 AND 开关与时序 / 能力入口 API 表面实测事实 / 10 条实现铁律 |

> ★ **为什么不直接放本目录**：本目录的加载是**路径触发**的——只要编辑的文件命中 `paths:`，
> **整份文件就进上下文**。可选规则若常驻这里，**绝大多数根本不启用该能力的项目**每次编辑对应代码
> 都要白读十几 KB，读完的唯一结论是"本项目不适用"。挪到模板位后，**未启用项目一个字节都不加载**，
> 启用项目装一次即享受自动加载，两头都不吃亏。
>
> **四条配套保证**（缺一则方案不成立，改动时勿删）：
> - **漏装会被硬拦**：已启用但目标位没有该文件 → `check_webmcp.py` 报 `rule-not-installed` **ERROR**，
>   不会出现"启用了却没规则可读"的静默失效；
> - **★ 模板位更新后，下游装的那份随升级自动刷新**：由
>   `scaffold.py::refresh_optional_rules` 承担——**安装位不在 bundle 下发面里**，
>   `force_overwrite` 的目录镜像与 `skip_all` 的 create-if-missing **两条路径都碰不到它**，
>   不专门处理就会永久停在安装那天的版本且无告警。**只刷新已安装的**（未安装不动，
>   否则未启用项目凭空背上常驻规则）；**下游手改过的不覆盖、只告警**。
>   ⚠️ 该函数**必须在 templates 目录镜像之前调用**——它要拿下游本地旧模板做三方比对，
>   镜像跑过就失去基准、正常升级会被误判成"本地修改过"而永久拒绝刷新
>   （脚手架单测 `test_scaffold_modes.OptionalRuleRefreshTest` 含反例）。另有 `check_webmcp.py` 的 `rule-stale`
>   **WARN** 做兜底可见性；
> - **升级不会删**：可选规则的安装位不在契约真源里，运行包把它当用户文件原样带过去，装好的那份不会在下次 upgrade 被抹掉；
> - **不会误报孤儿**：`scaffold_lib.py::OPTIONAL_INSTALLED_CONTRACTS` 已登记，
>   否则每个启用了该能力的下游都会永久顶着一条假的"脚手架孤儿文件"告警。
>
> **改动一律改模板位**（那是权威源）；装到本目录的是副本，改了无法回流、下次重装被覆盖。
> **★ 两个脚本分两层，别混用**（混用的失效方向是**全绿**）：
> - **跨端启用判定的唯一实现** = `python3 {{AIDP_HOME}}/scripts/check_client_mcp.py --version "{version}" --detect`
>   —— 客户端应用 MCP 能力**是跨端的**（Web / 小程序 / 移动 / 桌面），**WebMCP 只是它的 Web 端实现**。
>   任何"这个项目启没启用该能力"的判断一律调它；它读 `autopilot_decisions.client_mcp`，
>   并把存量的 `autopilot_decisions.webmcp` 兼容归一为 `client_type=web + implementation=webmcp`。
> - **Web 端专有事实**（secure context / 浏览器版本 / 启动开关 / `entry_symbols` / `launch_command`）
>   = `python3 {{AIDP_HOME}}/scripts/check_webmcp.py --version "{version}" --detect`，**仅在 `client_type=web` 且
>   `implementation=webmcp` 时才调**。⛔ 拿它去判非 Web 项目恒得 `enabled: false`，
>   通用半场就永远不会执行。
>
> 各处一律调对应那一个、**禁止各自 grep PRD**——一处判错就会给未启用项目凭空长出告警，
> 直接违反其「默认关闭」总原则。

约定 1–41 的索引摘要只维护在 `{{AIDP_HOME}}/reference/core-conventions.md`（编号 1–41 不变），其正文写「详规见 `{{AIDP_HOME}}/rules/X`」——「见约定 N」始终能解析到索引摘要 + 本目录详规；项目记忆文件（AGENTS.md / CLAUDE.md）只放指向它的入口。

## frontmatter 格式

```yaml
---
name: rule-name          # 可选，调试识别
description: 一句话描述    # 可选，帮助维护者理解用途
paths:                    # 必填，glob 模式列表；应尽量具体、只覆盖规则真正适用的范围
  - "code/frontend/**"
---
```

> ⚠️ **`paths` 别写 `**`（匹配所有文件）**——那等于把规则变成第二个常驻项目记忆文件、失去按需加载意义。写太窄又会漏加载，glob 是本系统最需仔细对待的部分。

## 维护边界（约定 16）

本目录是**脚手架契约文件**，随 `aidp-code-engineer` 脚手架下发/升级同步——**下游项目不应直接手改**（改后无法回流、下次升级被覆盖）。需变更详规 → 改模板项目的 `{{AIDP_HOME}}/rules/` 本体 → 镜像进脚手架 bundle（rules **与重跑 `sync_memory_md.py` 无关**：不进 tpl 内联，由 `runtime_layout.py::render_runtime` 整包渲染下发）。下游若确需项目特化，改用**嵌套 `code/{子项目}/AGENTS.md`（Claude Code 下为 `CLAUDE.md`）** 承载项目专属规则（属项目保护范围、不被覆盖）。
