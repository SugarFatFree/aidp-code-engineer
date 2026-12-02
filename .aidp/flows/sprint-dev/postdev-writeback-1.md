> 本片仅供 formal。先按 `{{AIDP_HOME}}/flows/sprint-dev/light-context.md` 核父身份；light 返回对应能力分支，不执行本片。

# sprint-dev · 开发完成后回写详情（Step X.0.0–X.6 + 收口）

> 分片 1/3：本片覆盖 X.0.0；随后依次 Read `postdev-writeback-2.md`（X.0–X.6）和 `postdev-writeback-3.md`（累进路径产物审计收口），不得省略。理据见 `rationale.md`。

---

## ★ 开发完成后：自动回写需求 + 设计文档（含研发需求回写）

**触发条件**：开发过程中引入了以下任一变更，必须同步到上游文档：
- 新增接口 / 修改接口签名
- 新增数据库表 / 修改表结构 / 新增字段
- 新增公共组件 / 页面 / 业务模块
- 新增外部服务依赖
- ★ 调整 context-path / 端口 / proxy 路径 / API 前缀（这类**配置事实**变更必须回写到 `*事实清单.md` 的「⚠️ 本次变更」表 + 主表对应行；不回写 = 下次 /sprint-design 回检会把当前代码判为"凭印象推断"）
- ★ **开发期发现"需求漏项"**—— PRD/研发需求未提但本 Sprint 实际实现的功能点。分支 A 场景常见（已规划 Sprint 开发到一半发现遗漏）；分支 B 场景已由 Phase 0B.1.1 提前处理，本 Step X.0 不再重复

### 回写步骤

#### Step X.0.0：★ 上游文档级联同步检测

**目的**：检测本 Sprint 对需求、设计、计划、用例四族的影响，按约定 22 登记与级联。

**与 Phase 0B.1.1 的关系**：按 `incremental-contract.md` 分档；S 卡＋台账，M 契约先行、docs 并行汇合，L 先完整文档。X.0.0 只登记新增漂移并复核档位；不重复已成文内容。既有文档级联用 `--ledger-cascade`，正式补充用 `--supplement`，落点分别核对。

**执行（命令端自动）**：先按 `light-context.md` 核父 action/budget。事实漂移登记继续执行；正式成文/级联须 document，审计须 docs-audit。未请求检查不作欠账。

1. **生成变更影响清单**（命令端用 Bash 扫描，输出表）：

   先复用 `development_scope.py` 的 `scope` 与 `sql_evidence`，再只对本任务变化内容核接口、页面、业务语义与文档事实。禁止全仓扫描现存 SQL 来判断本轮 DDL，不能用 `HEAD~1`、上游未推送集或刷新后的 HEAD 代替冻结起点。缺基线返回具体未核验事实，在已有 scope 内核影响，不自动扩大到全版本审计。

   输出 `memory/{version}/{user}/sprints/sprint-{NNN}-upstream-impact-{YYYYMMDD-HHMM}.md`：

   | # | 检测维度 | 变更内容 | 涉及代码位置 | 受影响上游文档 | 建议补充级别 |
   |---|---------|---------|------------|--------------|------------|
   | 1 | 新增接口 | POST /api/order/export | OrderController.export | 详细设计.md / 接口设计.md | L2+L3+L4 |
   | 2 | 新增表 | t_order_export_log | {NN}_订单导出日志表DDL.sql | 数据库设计.md | L2+L4 |
   | 3 | 新增业务规则 | 导出 >10000 行需异步 | OrderExportService.exportAsync | 详细设计.md | L2+L4 |
   | 4 | 需求漏项 | 导出格式选项 CSV/XLSX/JSON | UI 多选 + 后端分支 | **01_研发需求.md** | L1+L2+L3+L4 |
   | 5 | 计划偏差 | Sprint-{NNN} 实际工时 8d vs 计划 5d | 工时记录 | 01_研发执行计划.md | L3+L4 |
   | 6 | ★ 第三方 Mock→真实对接 | 第三方交付后切真实（删 Mock 桩/拦截、`VITE_USE_MOCK` 或 `@Profile("mock")` 关、`.env.*` baseURL 切真实端点）| xxxClient / .env.* / mock 开关 | **01_详细设计.md / 03_接口设计.md**（契约变了 +**01_研发需求.md**）| L2+L3+L4（契约变 +L1）|

   > **`vcs_mode=none` 本地证据**：开发入口须在 Phase 0A.5 删除或 Phase 1 改写前保存上述 local-before 快照。本步按围栏比较相同目录的内容哈希（含新增/删除），从实际变化文件提取接口、DDL、页面、规则和配置事实。空 Git diff 或当前结构不能证明零漂移；快照缺失/文件不可读时记 `evidence-missing`，审计本 Sprint 全部业务文件与上游文档，不跳过 X.0/X.2/X.3。
   > 本步骤的变更范围权威实现为 `development_scope.py`；`postdev-writeback-2.md` 的 Step X.2~X.3 仅在用户绕过 X.0.0 直接走兜底人工模式时单独触发。
   >
   > ★ **检测项 6「Mock→真实对接」要点**（约定 22 + 约定 26 阶段②/④）：切真实常**不表现为新增接口**（接口名没变、只是实现换成真实 client + baseURL），故易漏判。（余下理据见同目录 `rationale.md`）

   **跳过条件**：若清单为空（本 Sprint 完全按既存文档实现，零漂移）→ 终端打印「✅ 无上游文档变更，跳过 X.0/X.2/X.3」，直接进入 X.4。

2. **落盘形态锚定**：本段四级一律走 `--ledger-cascade` **直接改各族内容主文档正文** + 刷该目录 `00_索引.md` 生成时间；⛔ 不新建分册、⛔ 不占 `NN_` 序号（那是产品侧/口述累进的命名空间）。**无需锚定 NN**。落盘规则详见 `{{AIDP_HOME}}/reference/开发期族增量.md`「收口执行要点」第 3 条。

3. **★ 用户决策门**（仅 document 已授权且本轮到正式收口/显式 cascade-now 时适用；否则直接 3.8 攒批）：
   - **★ `--unattended`（autopilot `/loop` 无人值守）**：**绝不弹窗**——默认走下方选项 **(1) 自动级联补充**（4 文档级联同步是既定动作、非需人拍板的选择）；影响清单 `sprint-{NNN}-upstream-impact-*.md` 照常留档以便复盘。仅当 PRD `autopilot_decisions.on_decision_conflict` 声明 `pause`/`pause-notify` （后者额外发里程碑通知）且本轮命中「决策冲突」才转失败处置交人工。
   - **交互式（默认，用户在场）——★ 默认自动级联、不阻塞、无"跳过"口子（与 `--unattended` 一致）**：检测到上游文档变更后**默认直接走下方选项 (1) 自动级联补充**，无需征询用户即串行触发 L1→L4 补充；影响清单照常留档；**不弹 `AskUserQuestion`、无"(3) 跳过此次"选项**。
     - **唯一确认例外（破坏性变更门）**：仅当检测到**跨主文档破坏性变更**——主文档正文语义被推翻/删除而非纯增量（删既有接口/表/字段、既有业务规则被反转、既有 Sprint 拆分被推翻重排）——才用 `AskUserQuestion` 让用户确认（选项：① 按破坏性变更级联并在增量文档标注"结论取代"/ ② 保留旧结论仅追加新增量）。**普通增量（新增接口/表/字段/规则/用例）一律自动级联、不弹窗。**
     - **禁止降级为自由反问**：无论交互式还是无人值守，**都不得**以"变更较多/稳妥起见/要不要先这样"为由把本门降级为自发的范围/进度确认（见文首硬约束「统一决策纪律」）；所有决策只能走本步的结构化选项。

3.5. **★ 改动量档位判定门（`dev_scale`）——级联的【承载形态】按改动量伸缩，触发级别与硬门一律不变**

   > ⛔ 档位仅伸缩承载形态，绝不裁剪级联：L1 需求留痕、L4 自测用例、约定 22 检测项与触发级别任何档位都必须执行。动机见 `rationale.md`。

   **唯一实现 = `development_scope.py`**；按 `incremental-contract.md` 的规模围栏再次调用，使用相同冻结 `execution_context` 与实际 `DEVELOPMENT_FACTS_JSON`。读取 `risk_tier/complexity/cost/sql_evidence/ddl_unknown/impact_check_required`，不另写文件数阈值、整仓 SQL grep 或 upstream 未推送计数公式。DEV_FILES 只从 `cost.code_files` 读取，不能决定风险档位。当前树的已提交/暂存/未暂存/新文件/删除均由同一 baseline delta 定义；旧版本 CREATE 与本轮兼容 ALTER 不混算。

   **★ S（语义子档）的强制伴生项 =「受影响结论清单」**（动机 + 下游实测数据见同目录 `rationale.md`）：
   在 L1 需求留痕里产一张**逐条打勾**的表——列 = `# / 受影响落点（需求条目·ADR·用例断言·反向断言·
   铁律注释·REQ-XXX 代码注释）/ 位置 file:line / 旧结论 / 新结论 / 处置`；**空表或只写整体描述 = 未产出**。
   ⛔ 清单属**级联保证**、不属**档位承载**：任何档位都不省，S 语义子档只是**强制显式化**。

   - **落盘留痕**：更新 baseline `versions.{V}.sprints.{NNN}.dev_scale`（保留原字段，补 `{has_new_table, has_destructive, stage:"actual"}`），同步已有 `sup_scale.tier` 与契约卡实际档位，不覆盖其 REQ/PAGE/第三方原字段。越档时重新分配受影响任务，不拿旧修订完成证据放行。
   - **打印**：`改动量档位：S（2 文件 / 接口=否 表=否 语义=否）→ 契约卡＋四族短行，正式用例按 required 状态`。
   - **用户覆盖**：`--dev-scale` 留痕 `source:"user"`，新表/破坏性前置门不能被普通体量覆盖绕过。
   - **档位必须传给下一步四级级联**（`--scale={dev_scale}`），不得只写 baseline；缺省会回退 L 档。
   - **档位不影响的东西**：约定 22 检测/触发、L1 留痕、L4 用例、S 语义子档「受影响结论清单」、影响清单、破坏性确认、Sprint 归档和 memory 状态同步，任何档位均保留。

3.8. **★ 攒批而非即时级联（默认行为）——写台账，不当场跑四级**

   > ⛔ **本步若由子 Agent 执行**：派单简报必须带 `cascade_mode` + `dev_scale`，且 `ledger` 时
   > **不得罗列待改文档清单**（罗列 = 强制 `--cascade-now`，机制当场失效）。契约见「子 Agent 执行时的派单契约」。

   > **单一信源 = `{{AIDP_HOME}}/reference/开发期族增量.md`**（台账路径/格式/条目编号/收口点清单/清理规则/
   > 跨版本落点全在那份，本处**不复述**，只说明本步该做什么）。**进入本步第一动作 = Read 该文件。**

   主流程合并各 Agent 独占工作单与影响清单，按 `incremental-contract.md` 经 `alloc_id.py --kind C --scope changes` 原子预留连续号，再**串行按受影响的族登记增量册条目**（四族落点见
   `{{AIDP_HOME}}/reference/开发期族增量.md`；跨族**共用同一 `C-NNN`**、各记各的那一面，⛔ 不复述别族、不 grep 最大号、不让子 Agent 并发追加台账）
   （**不存在则从 `{{AIDP_HOME}}/templates/_开发期族增量.md` 拷贝骨架，⛔ 别自拟格式**——
   条目形态是 `pending_cascade()` 的机器判据，改写法它就一条都认不出、收口点永不触发），**然后直接跳到 Step X.4，本轮不跑四级级联**（X.0/X.2/X.3 就是四级级联本身，须整段跳过）。

   - **台账条目只记一行**：`- C-{NNN} · MM-DD HH:MM · 一句话 · sprint-{NNN}`，附必要的 🔴破坏性标记；不重复记录代码落点、L1~L4 级别、变更类型或档位。详述放影响清单，一句话无法概括时用 `--cascade-now`。
   - **攒批期间 append-only**：只追加、绝不改删已有条目。
   - 🔴 **破坏性变更同样进台账**（项目方知情选择：一律攒、不设例外），但**必须**① 条目标 `🔴 破坏性`
     ② 在台账「⚠️ 已知失准点」段登记**具体失准位置**（哪份文档哪一节现在是错的）。
     ⚠️ 这是本机制**唯一的已知风险敞口**：增量攒着只是"文档暂时不全"，破坏性攒着是"文档明确是错的"。
   - **原影响清单 `sprint-{NNN}-upstream-impact-*.md` 照常产出**（单次复盘用），两者不互相取代。
   - **★ 例外：显式 `--cascade-now` 立即级联**。本 flag 不因 test→close 自动置上；M 当前契约的完整文档由独立 docs 任务汇合，不重复消费同批义务。required=true 的正式用例仍须补齐；S 未要求实测则双重登记延期，不伪造用例已生成。
   - **打印**：`📥 已记入开发期变更台账 C-0NN（共 N 条待级联）；将于下次收口点批量级联`。
   - **同时在原影响清单末尾追加** `📥 已入台账 C-0NN..C-0MM（攒批，待收口点级联）`，作为合法终态标记；否则下轮会重复级联。

**L4 的生成时机**：档位不免除用例覆盖义务；本轮已安排实测或父链传 `--aiauto-test-required` 才生成正式用例，否则按步骤 3.8 先记用例族条目和延期状态。显式实测入口负责补齐后再跑，不得沿用延期状态跳过本次测试。

4. **级联触发规则**（★ **仅在收口点或 `--cascade-now` 时执行本步**；默认走上一步 3.8 攒批。
   收口时按台账**合并后**的总改动量重判档位，再按下表调用）：

   触发条件 → 触发哪一级的判定**按 `reference/core-conventions.md` 约定 22「4 级触发表」**（★ **逐条目独立判定、不按整轮取最大值**）。本步骤仅给出每一级对应的命令/SKILL 调用映射：

   > ⛔ 各级调用必须传递本次改动量 `--scale={dev_scale}`，由命令继续透传给 SKILL；不得误传整版 `req_scale`。漏传会回退 L 档。用例数与分册口径见各 SKILL，根因见 `rationale.md`。

   | 级 | 触发时调用（★ 均带 `--scale={dev_scale}`）|
   |----|-----------|
   | L1 研发需求 | 经 `/sprint-requirements --ledger-cascade [--unattended]` 编排（内部 `ux-logic-extractor` 增量 prompt 驱动）→ **就地改** `01_研发需求.md`。该命令无 `--scale` 入参 → **在调用 prompt 里以自然语言传达档位与目标篇幅**（S 档：只写本次改动涉及的功能点增量，不重述既有需求）|
   | L2 详细设计 | `dev-logic-architect`（增量 prompt 驱动）→ **就地改** `01_详细设计.md`·`02_数据库设计.md`·`03_接口设计.md`（按实际范围；通过 `/sprint-design --ledger-cascade --scale={dev_scale} [--unattended]` 编排）|
   | L3 研发执行计划 | `dev-execution-planner`（增量 prompt 驱动；通过 `/sprint-plan --ledger-cascade --scale={dev_scale} [--unattended]` 编排）→ **就地改** `01_研发执行计划.md` |
   | L4 自测用例 | 仅本轮已安排实测或父链明确要求生成时，经 `/sprint-selftest --ledger-cascade --scale={dev_scale} [--unattended]` 编排（内部 `dev-manual-testcase` 增量 prompt 驱动）→ **就地改**既有用例册。★ **用例数基线机检须同样显式传档**：`check_case_stats.py <路径> --scale {dev_scale}`（不传按 L 档只判 20 条硬下限）|

   级联铁律见约定 22；触发条件矩阵（"仅设计层变更"何时触发何级等）以约定 22 表为权威，本步骤不复述。

5. **执行 + 留档**：
   - 链路按上表逐级执行；每级 SKILL 输入显式包含上一级补充文档 + 既存基线 + 本 Sprint 代码现状
   - 任一级 SKILL 失败 → 暂停链路，保留已生成的下游 stub，提示用户人工接管（不静默继续）
   - 成功完成后在影响清单文件末尾追加：`✅ 级联执行结果：L1-OK / L2-OK / L3-OK / L4-OK`（缺级标 `-`）
   - 各目录 `00_索引.md` 追加本轮增量行（类型=补充 + 生成时间）

6. **级联未完成的留档兜底**（本兜底只针对**级联链中途 SKILL 失败暂停**、`skip-doc-sync` 显式跳过、或破坏性变更门未及处理等"未消化"残留）：
   - 影响清单文件保留在 `memory/{version}/{user}/sprints/` 目录
   - 下一次 `/sprint-dev` 启动时（无论分支 A/B），命令端在**分支 A/B 共用入口**（分支 B 无 Phase 0A，不能只挂 0A 末尾）扫该目录，若发现"未消化"的影响清单（**既无 `✅ 级联执行结果` 行、也无 `📥 已入台账` 行**——两者都是合法终态：前者=已级联，后者=已攒批待收口）→ 记录上轮残留的具体路径与归属；只在当前任务明确覆盖且 document 已授权时恢复。不得把旧 Sprint 工程塞入本次新任务，不逐项询问未请求工作

