# {{AIDP_HOME}}/reference/ — 按需 Read 的参考资料

> 模板仓库 `.aidp` 中的 reference 仅用于维护；下游安装后的本目录位于 `{{AIDP_HOME}}/reference/`。该路径由当前 Agent 的运行包确定。
> 本目录放**不需要常驻上下文、用到时才 Read** 的长文：约定细则分片、命令速查、SKILL 用途表、
> 初始化与文档索引、开发期族增量册详规、子 Agent 必读、参考实现骨架等。
>
> 与 `{{AIDP_HOME}}/rules/` 的分工：`rules/` 是**路径触发自动加载**（带 `paths:` frontmatter，编辑对应代码时才进上下文）；
> 本目录**不自动加载**，由项目记忆文件（`AGENTS.md`）/ 命令 / Agent 里的显式指针引导按需 Read。

## 文件一览

| 文件 | 内容 | 谁指过来 |
|---|---|---|
| `core-conventions.md` | 核心约定 1–41 的完整决策主行与细则指针，编号唯一权威 | 项目记忆文件；formal 读完整协议 |
| `task-routing.md` | 命令清单、意图路由、角色与 Skills 清单、运行目录适配 | 项目记忆文件；formal 按需加载 |
| `约定细则-1.md` ~ `约定细则-5.md` | 核心约定 1–41 中「有外置细则」那些条的子项 / Why / 示例 | `core-conventions.md` |
| `container-tools.md` | 容器工具以宿主用户运行（`docker_host_user.py`、`--check` 现有包装脚本、与入口护栏的关系） | 在项目里跑 `docker run/exec` 前 |
| `light-entry.md` | light 任务精简入口：固定流程、`light_task.py` 用法、硬边界、何时再读 `light-context.md` | `/sprint-dev`、`/sprint-bugfix` 独立 light 路径、`light-context.md` 开头 |
| `约定覆盖清单.md` | 核心约定 1–41 逐条的机器检查覆盖状态（自动拦截 / 须主动调用 / 非 light 触发 / 仅靠自觉），写明对应脚本与 hook | `core-conventions.md`、`light-entry.md`「动作 → 必读约定」 |
| `diagnostic-reproduction.md` | 排障必要低影响复现不重复确认、实际副作用判断、已有授权继承与敏感操作边界 | 项目记忆、`light-entry.md`、`light-context.md`、自有 bugfix |
| `review-evidence.md` | 已授权审查的报告结构、差量复用与等价证据 | `light-context.md` 的 review / full-cvl / equivalent-evidence 分支 |
| `命令速查.md` | 各命令的完整实操示例、flag 组合、7×24 前置、AI 测试入口前置规则全文 | `task-routing.md`「常用命令速查」 |
| `skills.md` | 各 SKILL 的详细用途 | `task-routing.md`「本项目使用的 Skills」 |
| `项目自研技能约定.md` | 项目自研、要交付下游 Agent 的技能源码位置（`code/skills/<id>/`）与版本化发布包约定（`release/`、保留 N 个、按需打包、包根布局铁律）；**全程可选** | `rules/code.md` 约定 18「可选落点」；`skills.md`；项目记忆 |
| `初始化与文档索引.md` | 初始化输入清单 + AIDP 范式文档索引 | 项目记忆文件两处 |
| `开发期族增量.md` | 约定 22「攒批级联」的**四族增量册**详规与收口点清单（**该条的单一信源**）| 约定 22 主行；`{{AIDP_HOME}}/commands/`{sprint-requirements,sprint-design,sprint-plan,sprint-selftest}.md（各写明「单一信源 = 本文件」）+ `sprint-dev.md`·`sprint-close.md` 引用 |
| `子Agent必读.md` | 项目级踩坑清单（**用户填充型**，见下）| `agents/frontend.md`·`agents/backend.md`、`/sprint-close` Step 5.1 |
| `上游调用日志参考实现.md` | 约定 40 的拦截器骨架（traceId 配对 / 截断 / 脱敏 / 二进制降级）| `rules/code.md`·`rules/backend.md` 约定 40 |
| `agent-tools.md` | Claude Code / Codex / DeepSeek Harness 的判定依据、记忆文件、SKILL / 命令 / 插件目录、工具名与定时循环对照 | 项目记忆文件「多 Agent 兼容」段、`agent_sync.py` 适配入口 |
| `基线采集器生成规约.md` | 约定 37 全量基线「代码 × 真实环境」采集器的**生成规约**（脚手架不内置采集脚本：由 Agent 探测 pom/package 依赖、`project.sql_dialect`、配置中心后生成到项目 `scripts/baseline/`；全程只读 / 凭据来自环境 / 输出打码 / 逐项核对报告 / 可重跑，生成后过 `check_collector_readonly.py` 只读断言）| `约定细则-5.md` 37.6；`flows/version/release-4.md` Step 3.3.7.9 第 3 步 |
| `来源标记与外部资源依赖.md` | 逆向生成「现状 / 约束 / 决策」三类陈述与 `〔来源：…〕` 标记写法、「应用会 / 不会自动做某事」的依据要求、外部资源依赖表（5 列）与上浮用户确认、配置注释写后果（B 类） | 约定 7、`/sprint-init*`、`/sprint-design` Step 4.2、`/version --reverse`、`release_baseline_check.py` 第 21–23 项 |
| `SQL方言能力表.md` | 部署 SQL 各数据库的幂等写法能力表（逐项注明「下游实测」/「文档所述」）+ 无法幂等语句处置 + 保护式 UPDATE 替代 `RAISE`（约定 37.3-11 / 37.3-12） | 约定细则-5 37.3-11、`release_baseline_check.py`「普通SQL」、`agents/architect.md` |
| `部署操作约定.md` | 默认部署动作、部署文档时机与内容、SQL 台账精简口径（命令侧规则，不复制到下游 `docs/deployment/`）| `/version` 规划期与发布期集中校准、`docs/deployment/README.md` |
| `SKILL编排层接入.md` | 版本规划四个子命令接入 SKILL「编排层调用协议」的命令端契约（入参来源 / 移交清单校验 / 打点落盘）| `/version`、`/sprint-requirements`、`/sprint-design`、`/sprint-plan`、`/sprint-selftest` |

## ⛔ 维护边界（约定 16）

本目录是**脚手架契约文件**，随 `aidp-code-engineer` 下发/升级同步 —— 下游直接手改会在下次升级被覆盖。
需变更详规 → 改模板项目本体 → 镜像进 bundle。

**唯一例外：`子Agent必读.md` 是「用户填充型契约」。** 脚手架只发骨架（含 `<填写：…>` 占位符），
下游在开发期持续往里累积项目专属的坑。判定走 `scaffold_lib.py::decide_user_fillable()`，**权威判据 = 指纹台账**
`.aidp-user-fillable.json`（记「上次写给下游的那份骨架」的 sha256）：

| 下游那份 | 判定 | 动作 |
|---|---|---|
| 与台账指纹**逐字节相等** | 没人填过 | **刷新骨架** + 更新台账 |
| 与台账指纹**不同**，且新骨架 = 台账骨架 | 填过了，骨架没变 | 无动作（无可合并） |
| 与台账指纹**不同**，且新骨架 ≠ 台账骨架 | 填过了，骨架有变化 | **不覆盖**，进 `.aidp-rewrite-queue.txt` 交 Agent 语义并入新骨架段落；`finalize_upgrade.py` 收口时台账推进到新骨架 |
| 已等于新骨架 | 幂等 | 无动作（顺手补台账）|
| 台账缺失 | 与上一版脚手架安装件相等 → 刷新；否则退回 `_has_user_content()` 兜底 | 只朝「保护」一侧失真 |

⛔ 判据**不是**「占位符是否全部消失」——该文件有十几个槽位，团队填 2~3 个是常态，
按「填满才保护」会制造安全错觉。
⛔ 也**不能**拿下游内容去比【新】骨架：上游一删改行，下游那份**未经任何填写的旧骨架**里就会
出现「新骨架没有的行」→ 恒判已填 → **骨架升级对存量下游永久不可达**（实测 5 个历史骨架误判 4 个）。
⛔ 保护 ≠ 丢弃：保护分支**必须入改写队列**，否则新增必读段 / 新槽位 / 新维护规则对填过的下游
永久到不了，且连一条待办都不留。收口时机 = `/sprint-close` Step 5.1。
本文件**不参与** `verify.py::check_contract_drift` 的指纹比对（按设计允许偏离）。

## 新增文件时

1. 必须有**至少一处指针**指过来 —— 否则实际上没人会读到它。⚠️ **反向指针（本目录某文件有没有被指过）目前没有机器门**：`verify.py` 的孤儿检查只管本体↔bundle 镜像，`check_singlesource_pointer.py` 只做**正向**指针可解析性；第 2 点的登记一项由 `check_readme_registry.py` 守。靠人守。
2. 在上表登记一行。
3. 在**模板仓库**跑一次 `python3 skills/aidp-code-engineer/scripts/mirror_to_bundle.py` 镜像进脚手架（⛔ 下游没有这一步：那是模板仓库专用的维护脚本，且下游根本没有 `.aidp` 这个维护源目录可镜像）。
