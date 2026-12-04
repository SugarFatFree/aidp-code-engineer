# light 精简入口（日常开发/修复默认路径，按需 Read）

> 本文件是 light 任务的**速览入口**：普通 `/sprint-dev`、`/sprint-bugfix` 走下面的固定流程即可，**不必通读** `flows/sprint-dev/light-context.md`（执行策略单一信源，20KB）。仅在下方「何时再读全文」所列情形才按节 Read 它；formal 路径不使用本文件。

> 文中 `python3` 即本机 Python 解释器：系统只有 `python`（或 `python3.x`）时照样替换命令名，脚本与护栏对 `python`/`python3`/`python3.x` 一视同仁，护栏报错里的提示命令也会按本机可用名给出。

## 排障先复现

用户贴报错/curl 并要求排查时，先 Read `{{AIDP_HOME}}/reference/diagnostic-reproduction.md`，按实际副作用执行必要低影响复现，不再问“要不要请求看看”。只读诊断不要求先建开发任务；确需改代码时再走下方入口。请求目标、业务写权限和宿主限制不因这一规则扩大。

## 1. 固定流程（一步一个命令）

```bash
# ① 入口：resolve + route(dev) + 读取分支策略 + 绑定本任务（嵌套/续跑只继承 --execution-context）
python3 {{AIDP_HOME}}/scripts/light_task.py start --root . --version "{version}" \
  --write-set "{实际写集路径}" --acceptance "{本轮可核验业务结果}"
# branch_needs_choice=true 时先按项目记忆的「工作分支偏好」保存选择，再带返回的 context 重跑 start。
# --version 缺省取项目最高版本目录（返回 version_source=inferred）；缺任何必填项时报错里带完整可复制命令。
```

宿主提供会话 ID 时，给 `start` 传 `--session-id`（或设置 `AIDP_SESSION_ID`），与 hook 的 `session_id` 对齐；被拦截时按提示中的当前会话 ID 绑定。只有 `entry_bound=true` 才完成编辑前置。无会话 ID 的宿主使用明确的项目任务标记；并行子 Agent 必须传各自 `AIDP_EXECUTION_CONTEXT`，不能依赖共享标记切换任务。测试范围校验和入口校验分别控制，开关与适配说明见 `agent-tools.md`。

② **固定前置并行判定**：绑定入口后、实现前，按 `flows/sprint-dev/light-parallel.md` 列候选写集与读/改规模，运行 `dispatch_plan.py` 并输出 `decision`、`reasons`（冲突时列 `conflicts`）。满足 ≥2 个不相交写集且各读≥3 或改≥2 文件时默认并行；其余明确理由后串行。主流程为并行项 fork 受限子 context，子任务只用自己的 context，保留分片，不能沿用父宽 context 做窄选测。`start`/`revise` 的 `write_set_advice` 只提示宽目录成本；建议在用户需求内细化到具体文件或最小模块，不拒绝也不改授权。
③ **实现**：只改写集内文件。**编辑 `code/**` 之前显式 Read 对应规则**（Codex / DeepSeek Harness 没有按路径自动加载，漏读即漏守约定）：`code/frontend/**` → `{{AIDP_HOME}}/rules/frontend.md`；`code/backend/**` → `rules/backend.md`；任意 `code/**` → `rules/code.md`；其余路径无需读。
④ **静态**：按 `flows/sprint-dev/verification-inputs.md` 先跑只读 `plan-validation`，再按项目工具链检查并修复；缺工具/失败如实保留。修改稳定后再选测，固定顺序为「静态 → 选测 → 测试」，子任务和主流程合并验证都遵守。选测期间停止编辑；遇到 `TREE_CHANGED`，停止修改后重试，复用有效缓存。
⑤ **相关测试 + 汇总**：并行子任务只用子 context 做 `select` → `run`，不写父 scope/汇总；全部返回并完成串行项后，主流程用父 context 对合并总写集完成静态检查，再统一生成最终总 scope、运行相关测试及汇总（一条命令完成 选测 → 执行 → 汇总）：

```bash
EXECUTION_CONTEXT="{start 返回的 execution_context}"
python3 {{AIDP_HOME}}/scripts/light_task.py all --root . \
  --execution-context "$EXECUTION_CONTEXT" --runners-json "$UNIT_RUNNERS_JSON" --env-id "$TEST_ENV_ID"
# 也可分步：select（选测+白名单）→ run（命令守卫 + test_ledger run-scope + verify）→ report（verdict）
```

已知实际改动文件时给 `select/all` 加 `--changed-files FILE…`，脚本会核对任务基线，不能漏传任务变化；目录写集仍可用于授权。测试并发由 `run/all --max-parallel N` 启用，同时需在 runner 中声明 `parallel:{"enabled":true,"workers":1}` 和运行器要求的单 worker 参数；`batch_size` 或 `group_by:"directory"` 在选测时冻结显式文件分组。默认串行，共享根进程额度，具体配置见 `light-context.md`「test」。

⑥ **读 report**：父 scope/报告与子 scope/证据文件分开保留；不得覆盖分片或把子任务通过直接当作合并通过。`verdict=PASS` 直接收口；`FAIL` 看 `known_failure_diff.new_failures`，真实新失败交原实现者修复（自有 `bugfix` SKILL，`report_mode=evidence-only`；传父 context 与明确 failures/真实证据/写集/验收，见 `reference/skills.md`，不创建问题 Markdown）后只复验失败项（`run --reselect`）；`UNVERIFIED`/`unmapped`/`unrunnable` 如实列出，不得写成已覆盖或 PASS。
⑦ **开发任务收口**：`entry_context.py check`（本任务必要证据齐备后 `complete`；只有上下文已有交付 grant 才要求相应回执，纯交付请求不走本步），参数取自 report 的 `scope_hash`、`run_ids`、`env_id` 与 static 的 `evidence_file`；围栏见 `light-context.md`「close」。终端结果按 task 范围列 PASS / 不适用 / 未执行 / FAIL / 阻塞，不写报告 Markdown、不建 Sprint。

## 2. 硬边界（脚本与 hook 会拦，别绕）

| 事项 | 做法 |
|---|---|
| 测试命令 | 只跑显式测试文件/节点 ID；**禁止整目录、无参数、全量**（`test_command_guard.py` 拒绝，`light_task.py` 不生成此类命令）；手工运行也走 `test_command_guard.py wrap -- CMD...` |
| 失败基线 | **禁止 `git stash` 对照**；已有失败用 `test_baseline.py record/diff` 的「已知失败基线」，只处理「新失败」 |
| 长时测试 | 宿主后台工具运行 `test_command_guard.py wrap --timeout 300 --log FILE -- CMD...`，接收自然完成通知；超时按规模设定，失败/取消/异常退出均收尾，不无限等日志或 `.exit`；详见 `rules/code.md` 约定35 |
| 授权 | 默认只有 `implement`、`static`、`related-test`；review / full-cvl / 文档须本轮真实请求，不得自行追加；普通 commit / push / deploy 由用户一句话授权，只做 git commit、git push、项目现有部署脚本，不建 context/grant/回执文件，不为纯交付调用 check/complete |
| 普通推送 | 按约定31.5：CICD 未启用不观察；启用且分类需监听时只读 `cicd_watch.py`，现场取得 commit，不需 version/context、不写 baseline、不 trigger/retry/探针 |
| 提交前门禁 | `commit_gate.py --quiet` 只输出决定性摘要（有无欠账、退出码、级联总数、错误前 5 条，<2KB），完整 JSON 已写 `memory/.aidp/commit-gate-last.json`；要完整内容才加 `--full` |
| 无 Git | 可开发、显式文件本地测试、本地归档；自动 test_scope/相关证据链需有效 commit，记 `UNVERIFIED / unsupported:vcs-disabled`，不称完整闭环、不自动 `git init` |
| 范围 | 写集扩大**在同一任务内增量**：`light_task.py extend-write-set --root . --execution-context CTX --add-write-set <路径>`（或 `entry_context.py revise … --add-write-set <路径>`），无需重新 start，旧选测/运行结论随之失效、重跑 select；light 不建 Sprint/卡片，不改 activeContext/progress |
| 部署资产 | `docs/deployment` 内相关数据库脚本、实际配置文件可随开发/修复实时更新；操作手册、说明、清单和台账等文档性内容集中在版本规划/正式发布整理 |
| 并行 | 实现前固定按 `flows/sprint-dev/light-parallel.md` 跑 `dispatch_plan.py` 并输出决定理由；并行项使用受限子 context，父总 scope 与汇总由主流程独占，子分片保留 |

### 被入口护栏拦截的写法与替代（别靠试错）

护栏只拦 `code/**`（及任务 `write_set` 之外的 code 路径）；拒绝信息分三类，各带类别、命中片段和替代写法。

| 拒绝类型 | 常见成因 | 替代 |
|---|---|---|
| 协议未完成 | 未 start/resolve、未读 branch-policy | 按提示命令补齐，再编辑 |
| 超出 write_set | 范围从后端扩到前端等 | 照报错里的 `entry_context.py revise … --add-write-set <目录>` 原地扩写集 |
| 静态分析无法判定 | 目标含变量/通配符、循环内写、未知 `eval`、`python` 里动态路径 | 优先 Write/Edit 工具；或改写成**字面量路径**的单步命令 |

可以直接用的写法（目标是字面量路径且在 `write_set` 内即通过）：`cat >> code/…/a.py <<'EOF' … EOF`、`python3 - <<'EOF' … EOF`（程序里写常量路径）、`sed -i 's/旧/新/' code/…/a.py`（只检查文件参数，`s/…/…/` 里的字符不算通配符）。**scratch**：临时内容写 `memory/.aidp/scratch/` 或 `/tmp`，重定向与 heredoc 均不拦。容器：`docker cp/exec/run` 写容器内部是外部副作用，走授权提示；bind mount 到仓库的路径按宿主源路径校验，详见 `reference/container-tools.md`（用 `--user` 避免 root 属主产物）。拿不准时先离线自检，不执行命令：`python3 {{AIDP_HOME}}/hooks/pretool-guard.py --explain "<命令>"`。

## 3. 何时再读 `light-context.md` 全文（按节）

- 增加/撤销动作授权、`authorization_source`、`revise` → 「入口、继承与 grant revision」
- 直接调用工具/Agent、预算 reserve/settle、失败与重试规则 → 「执行围栏、预算与失败」
- 规模预判 `development_scope.py`、C 号登记、用例族 defer → 「prepare / dev / repair」
- review / full-cvl / 等价证据 / 已授权 commit·push·deploy 收口 → 「test」「close」
- 子命令嵌套、`bind-sprint`、fork → 「入口、继承与 grant revision」末段

## 3b. 动作 → 必读约定（light 默认不加载 `core-conventions.md`，遇到下表动作再按需 Read）

只 Read `{{AIDP_HOME}}/reference/core-conventions.md` 中表内所列编号的条目（行首 `N. **`，每条是「决策要点 + 详规指针」），再顺着指针读详规；条目里讲 formal Sprint / 版本规划的部分对 light 不适用，以 `light-context.md` 为准。哪些约定有机器检查、哪些只靠自觉：见 `{{AIDP_HOME}}/reference/约定覆盖清单.md`。

| 本轮要做的动作 | 先读约定 | 详规落点与要点 |
|---|---|---|
| 用户随口给出环境地址 / 登录账号 / DB 连接 / 写操作授权（任意对话） | 38 | 本轮就归档到当前版本 `研发自测/01_测试环境与账号.md`，生产 / UAT 凭据不入库；`check_env_archive.py` 只在 `--capture` 与 autopilot 0.6bis 对账时跑，light 不自动跑，只能靠本行 |
| 判断本任务是 light 还是 formal、是否创建 Sprint | 2、3、41 | `light-context.md`；自然开发 / 修复默认 light，不建 Sprint、不增授权 |
| 改 `code/frontend/**` | 4、5、26、28、39 | `rules/frontend.md`（步骤③已要求读）；原型对齐、公共组件、还原度规则 |
| 改 `code/backend/**` | 23、27、40 | `rules/backend.md`；DB 约束前置校验、配置热刷新、上游调用日志 |
| 任意 `code/**`：注释 / 新建目录与 README / 拆分复用 / 同名历史模块 / 引入新依赖 | 17、18、19、20、28、29 | `rules/code.md` |
| 调用第三方 / 上游接口，或写 mock | 26、40 | `rules/code.md`；`reference/上游调用日志参考实现.md` |
| 建表 / 改表 / DDL / SQL 脚本 | 6、23、25、37 | 先读 `memory/databaseBaseline.md`；`reference/部署操作约定.md` |
| 改配置文件、部署脚本、`docs/deployment` | 25、32、37 | 原文件为权威、Markdown 不复抄配置；webhook / 密钥只写环境变量名；`reference/约定细则-5.md` |
| 新增接口 / 表 / 页面 / 业务规则，口径或范围变更，推翻已落文档的旧结论 | 12、22、34 | `reference/开发期族增量.md`（只记增量册，收口点才级联）；`reference/约定细则-4.md` |
| 做影响架构的技术决策，读架构约束 | 7、8 | `docs/architecture/`；ADR 追加到 `memory/systemPatterns.md` |
| 运行 / 编写测试、验证，或想起服务 / 完整构建 | 35、41 | `rules/code.md`；默认静态验证 + 相关单测，起服务与完整构建须用户显式要求 |
| `git commit` | 13、22、24 | Conventional Commits、一次提交只做一件事；提交前 `commit_gate.py --quiet` |
| `git push` / CICD / 部署 / 里程碑通知 | 24、31、32 | `reference/约定细则-3.md`；本文件硬边界表「普通推送」 |
| 派发子 Agent / 并行 | 36、41 | prompt 必带父 `execution_context`、revision、action、budget、输入 hash 与写集 |
| 改 `{{AIDP_HOME}}` 下契约 / SKILL / 命令，写契约正文 | 16、21、30 | 下游不改 SKILL 与契约；正文只陈述最终行为、不写版本号戳 |
| 新增版本规划文档、多文件编号、产出目录 | 11、14、15 | 中文文档名；`00_索引.md` + `01_` 起编号；目录按 `{version}/{user}/` 隔离 |
| 仅 formal / 版本规划 / 发布：Sprint 归档、Bugfix 文件、基线对账、双轨部署基线 | 1、9、10、33、37 | 走对应命令时读完整协议；light 不触发 |

## 4. 输出与退出码（`light_task.py`）

stdout 末行恒为 JSON。退出码 0 = 已核验成功或明确 NOT_APPLICABLE；1 = 测试 FAIL / 存在新失败；2 = 输入错误、授权缺失、命令守卫拒绝或未核验。`report.verdict` 取值：`PASS`、`PASS_WITH_GAPS`、`KNOWN_FAILURE_ONLY`、`FAIL`、`UNVERIFIED`、`NOT_APPLICABLE`。
