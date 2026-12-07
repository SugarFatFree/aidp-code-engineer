# aidp-code-engineer — 模板仓库维护记忆

<!-- memory-loss: ignore 「待优化项：测试并行化（尚未实施）」已按该项落地并改写为「测试性能与并行化（已实施）」，属有意替换而非丢失 -->

> 本文件只服务于**本仓库自身的维护**，⛔ 不下发。
> 下发给下游项目的记忆正文是 **`.aidp/AIDP-AGENTS.md`**（会话流程 / 命令入口 / 核心约定 1–41 等）——本仓库自己不跑 `/sprint-*` 命令、也不调用那些 SKILL，维护时按需 Read 即可。
> Claude Code 经 `CLAUDE.md`（一行 `@AGENTS.md`）加载本文件；Codex / DeepSeek Harness 直接读本文件。

## 项目一句话描述

**aidp-code-engineer** 是通用的 AIDP（AI-Driven Iterative Development Paradigm）模板项目与同名脚手架 skill：把「版本规划 → Sprint 执行 → 7×24 无人值守 → AI 自动化测试 → 发布归档」这套范式下发给下游项目，支持 Claude Code / Codex / DeepSeek Harness。

## 语言

面向维护者的说明、计划、总结一律中文；代码、命令、配置键、专有名词保持原文。

## 仓库地图（改什么 → 去哪改）

| 想改的内容 | 落点 |
|-----------|------|
| 下游项目记忆正文（会话流程、命令入口、核心约定） | `.aidp/AIDP-AGENTS.md` |
| 命令 / 命令分片流程 | `.aidp/commands/`、`.aidp/flows/` |
| 角色、编码规则、约定细则与参考 | `.aidp/agents/`、`.aidp/rules/`、`.aidp/reference/` |
| 下发 SKILL / 插件 | `.aidp/skills/`、`.aidp/plugins/`（⛔ 脚手架 skill 不在这里，见下一行） |
| 确定性脚本与回归测试 | `.aidp/scripts/`、`.aidp/scripts/tests/` |
| hook / 报告与部署模板 | `.aidp/hooks/`、`.aidp/templates/` |
| 范式文档 | `docs/init/` |
| 配置骨架 | `memory/aidp-config.yaml`、`memory/README.md` |
| 脚手架引擎（init / migrate / upgrade / verify） | `skills/aidp-code-engineer/`（`assets/` 是生成物，⛔ 不手改） |
| 范式版本号 / 变更记录 | `版本变更历史.md` |
| 主要命令的设计目标基线 | `设计目标.md` |

- **本仓库不携带 Agent 适配层**（`.claude/`、`.codex/`、`.dsh/`、`.agents/` 已整目录忽略）：维护者本地用哪个 Agent，就建对应标记目录后跑 `python3 .aidp/scripts/agent_sync.py`。
- **两个单一信源分开放**：`.aidp/` = 下发给下游的契约本体（命令 / 流程 / 规则 / 下发 SKILL / 脚本 …）；根级 `skills/aidp-code-engineer/` = 脚手架引擎自身（标准 skill 仓库结构，不属于下发契约，由 `mirror_to_bundle.py` 把 `.aidp/` 镜像进它的 `assets/`）。
- **模板 `.aidp/` 只用于维护**：下游安装后不存在根 `.aidp/`；仅 Claude Code 时运行真源为 `.claude/`，使用 Codex / DeepSeek Harness（含并存）时共享真源为 `.agents/`，Claude Code 从 `.claude/` 读取装配副本。下发文档以 `{{AIDP_HOME}}` 表示安装后的运行真源。
- **命令适配由 `agent_sync.py` 生成**：Claude Code → `.claude/commands/`，Codex → 官方发现根 `.codex/skills/aidp/`，DeepSeek Harness → `.dsh/commands/`；增删 `.aidp/commands/` 后重跑该脚本。Codex 命令正文中的 `/foo args` 按适配前言确定性读取 `.aidp/commands/foo.md`，并原样传递子命令 `$ARGUMENTS`。

## 工作分支

本仓维护已由用户选择：**直接修改当前分支**。需求修改、漏洞修复及其复验沿用任务开始时的分支，不自动新建分支、切分支或创建 worktree，也不重复询问。用户本轮明确指定其他策略时才按指定执行；该选择不构成提交、推送、合并或删除分支的授权。此偏好只管本仓，下游分支策略由脚手架首次询问并保存在各项目配置中。

## 提交规范

Conventional Commits（`feat:` / `fix:` / `docs:` / `refactor:` / `test:` / `chore:`），一次提交只做一件事；脚手架同步可用 `chore(skill): sync aidp-code-engineer`。

## 维护验证：默认按影响范围

本节只管本仓维护，不下发。**审计、修复、提交和版本号更新都不自动触发全量回归**；先判断改动影响，再选择足以验证本次行为的检查。

| 本次工作 | 默认验证范围 |
|---|---|
| 纯审计、未改代码 | 只读检查；对疑点做最小反例验证 |
| 局部代码修复 | 对应测试文件或用例，加直接受影响的调用链检查 |
| 文档、命令或配置调整 | 适用的引用、CLI 参数、语法、镜像及格式检查；行为变化补实际调用反例 |
| 跨多个基础模块的发布验收 | 先评估定向覆盖；只有不足以覆盖联动风险时，才执行一次最终全量 |

- **先界定影响范围**：验证前在终端简要说明「改变了什么契约 → 哪些直接调用方/消费者受影响 → 对应测试或夹具 → 本轮检查」。按行为影响选择，不按改动行数，也不只看修改文件名；无需新建验证文档。
- **消费者必须纳入**：函数校验、CLI 参数、JSON 输出、冻结数据格式或流程入口发生变化时，搜索其直接调用方和依赖它的测试。提供方自己的测试通过，不能替代消费者测试；例如摘要字段迁入完整报告、用例校验新增已提交内容前置，均须检查消费方式与旧夹具。
- **断言与夹具守真实约束**：优先验证实际调用和行为；只有文字本身是契约时才断言固定措辞。夹具须满足被测分支之外的合法前置，负例要确认到达预期拒绝分支；不得通过放宽实现、删除核心断言或接受任意提前异常使测试变绿。
- **旧结果有适用边界**：被测内容、相关依赖实现/契约、夹具、环境及检查条件均未变化时才复用结果。测试通过后又修改其依赖模块，对应消费者的旧结果即须重新核验；只复验受影响部分，不连带重跑已确认无影响的部分。
- **在当轮收口**：审计或修复完成、交付/提交前，逐项核对本轮行为变化是否已有有效验证结果；不能把“先测过、后又改过”的结果当作最终通过。纯文案或格式调整只补适用静态检查，不以全量回归代替遗漏的影响分析。
- **全量触发条件**：用户明确要求全量回归，或跨基础模块发布验收确有必要。后者执行前须说明涉及哪些模块、定向验证为何不足；“正在审计”“准备提交”“更新版本”本身不是理由。转贴反馈中的全量建议不自动构成本轮授权，用户明确采纳其验证范围时才按授权执行；已明确授权不重复询问。用户要求只读、不测试或仅轻量验证时，不自行扩大。确需全量时，在编辑及适用同步完成后执行一次。
- **如实记录**：区分通过、失败、未执行与环境不可用，说明验证范围及剩余缺口；工具或依赖缺失先定位环境，不登记为业务缺陷，不把中止或跳过当成通过。
- **后台测试收尾**：给测试命令有限超时并用宿主后台工具自然完成通知；不另挂无期限 `until grep` / 标记文件等待 / `tail -f`。失败、取消、超时或进程退出后读取实际终态并关闭本任务监控；缺汇总或退出证据记未核验，不无限续等。常驻调度的有意循环不受此一次性等待规则替代。
- **★ 审计任务收尾清理 /tmp**：本仓回归测试大量 `mkdtemp`/`TempRepo`，被中断或失败时目录留在 `/tmp`，长期累积可达上万目录、数 GB，拖慢 `mkdtemp`/`rmtree` 并吃磁盘。**每次审计/全量回归任务完成后，运行 `python3 .aidp/scripts/tests/cleanup_tmp_test_leftovers.py` 清理**——只删 `/tmp/tmp*`、`/tmp/aidp-*` 前缀且**无进程占用**的测试残留，占用中的自动跳过，只读文件先放开权限再删；`--dry-run` 只报告、`--json` 机器可读。该脚本属**本模板专属**（位于 `.aidp/scripts/tests/`，随 `TEMPLATE_OWNED` 不下发，下游项目没有、也不需要它），`run.sh` 全量跑完也会自动调用一次。
- **全量入口**（仅满足上述条件时）：`bash .aidp/scripts/tests/run.sh`。shell 负责调度和汇总，实际运行 Python 测试及少量 Node.js 测试；已包含脚手架侧测试，不再叠跑一遍脚手架全套。
- **脚手架侧单独验证**：优先选择 `skills/aidp-code-engineer/scripts/tests/` 中受影响的文件或用例；确需覆盖整个脚手架侧时用 `python3 -m unittest discover -s skills/aidp-code-engineer/scripts/tests`，不与已覆盖它的 `run.sh` 重复执行。`verify.py` 不运行回归单测。

### 测试性能与并行化（已实施）

- **安装器热点已修**：`scaffold.py` 的事务日志把「路径祖先/后代匹配」写成 `for p in before: p in relative.parents`，单次 init 曾因此耗时 12.8s；改为登记时建后代索引后，init ≈5s、upgrade ≈4s（`runtime_layout` 另有正则编译缓存、单趟校验、行级预筛三处同族优化）。下游每次安装都受益。
- **`run.sh` 支持并行**：`RUN_JOBS=N`（默认 1 = 原串行行为）按 N 路并发执行套件；每个套件独立日志与终态文件，主进程按登记顺序汇总，输出格式、断言计数口径与退出码与串行完全一致。`wait -n` 需 Bash ≥ 4.3。
- **脚手架侧单文件已拆分**：原 `test_scaffold_modes.py`（4043 行、208 用例）按连通分量拆为 `test_scaffold_{init,upgrade,migrate,preflight,verify,diagnostics}.py` 六个套件 + 共享夹具 `_scaffold_modes_common.py`；类间共享的 `_legacy` 旧布局构造抽成 `legacy_tree()`，跨文件不再相互 import。
- **并行安全性**：用例均在 `tempfile.mkdtemp()` 独立目录内，无 `os.chdir`、无固定 `/tmp` 路径、无共享可变全局（模块级只有 `BUNDLE_VERSION` 常量与只读 `FAKE_DSH_SH` 字符串）；`assets/` 只读。仍建议并发度不超过核数。

## ★ 模板 ↔ 脚手架同步与静态检查（按改动适用，commit 前完成；⛔ 不手工 `cp`）

```bash
# ① 下发记忆源 → 脚手架模板（改过 .aidp/AIDP-AGENTS.md 时）
python3 skills/aidp-code-engineer/scripts/sync_memory_md.py
# ② 本体 → 脚手架 bundle 单向镜像（--check 干运行，有漂移 exit 1）
python3 skills/aidp-code-engineer/scripts/mirror_to_bundle.py
# ③ 模板自检（镜像类 ERROR 应为 0）
python3 skills/aidp-code-engineer/scripts/verify.py . --template --read-only
# ④ 文档引用与开源卫生（CI 同样必跑；私有痕迹按模式识别，需按具体名称扫描时加 --denylist <本地文件>）
python3 .aidp/scripts/check_code_symbol_refs.py
python3 .aidp/scripts/check_cli_invocation.py
python3 .aidp/scripts/check_private_markers.py
python3 .aidp/scripts/check_runtime_paths.py --root .
python3 .aidp/scripts/check_script_callers.py            # 护栏必须有调用方：新脚本没接进调用方即 ERROR
```

- **需同步的范围**：`.aidp/AIDP-AGENTS.md`、`.aidp/{agents,commands,rules,flows,reference,hooks,templates,skills,plugins}`（受版本门控，单一信源 = `scaffold_lib.py::GATED_DIRS`）、`.aidp/scripts/`（不受版本门控，字节不同即覆盖下发；模板回归单测 `tests/` 与设计目标 baseline 不下发，见 `scaffold_lib.py::TEMPLATE_OWNED`）、`docs/init/`、`docs/**/README.md`（不含版本目录）、`docs/architecture/` 三份约束骨架、`memory/README.md`、`memory/aidp-config.yaml`、脚手架 `sources/`（下游根文件与项目级 memory 模板真源）。
- **不进脚手架**：本文件、`设计目标.md`、`code/` 业务代码、版本化迭代产出（`docs/*/{version}/`、`memory/{version}/`）、已填真实内容的项目级 memory。
- **目标↔实现背离检查（可选，不阻断）**：派子 Agent 按 `.aidp/agents/aidp-compliance.md` 语义维度 4 逐条核 `设计目标.md` 的 G-* 锚点，产出「已落地 / 形式落地 / 未落地」清单。

## ★ 范式版本号自增铁律

- **唯一合规触发 = 用户在本次请求里明确要求 bump**（"版本号更新至 X" / "自增版本号"）。"本轮含真实功能修改"不是自我授权；上一轮授权只对那一轮有效。
- 版本号落点：`版本变更历史.md`「当前范式版本」（权威）→ `assets/SCAFFOLD_VERSION` / `CONTRACT_MANIFEST.json`（脚本派生）；改版本只用 `bump_version.py`。
- **`版本变更历史.md` 条目篇幅**：一条通俗摘要、只记最终交付功能，**每条 ≤50 字、最多不超过 100 字**；改动多 / 超长时只留最核心一句，细节归 git commit。
  > ⚠️ **本条只约束模板仓库自己，⛔ 不得写进下发面**：`版本变更历史.md` 是模板仓库专属、从不下发（`assets/root/` 只有三个 `.tpl`）。下发面里一句祈使句会让下游 AI 照做 —— 而它照做的方式是**把这个文件在自己仓库里建出来**；这类**指令泄漏**由 `check_template_only_leak.py` 判 ERROR。
- **纯审计不 bump**（一致性、计数、错别字等内部修复）。
- **⛔ 也不要建议 bump**：版本号是用户的决策域。改了**会下发的契约正文且改变下游 AI 行为**时，同版本下游确实收不到（`scaffold.py` 仅在 `项目版本 < 脚手架版本` 时覆盖已有契约）—— 这是已知事实，**不必在汇报里提**：不写"建议 bump 一个 patch"、不问要不要升。改完停在当前版本即可。
