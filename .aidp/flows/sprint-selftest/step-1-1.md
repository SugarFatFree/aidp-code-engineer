# sprint-selftest · Step 1 详情〔1/2〕— 调 dev-manual-testcase 前的准备与参数

> 本文件是 `/sprint-selftest` 命令 **Step 1** 的完整详细步骤 **第 1 片（共 2 片）**，覆盖：启动横幅 / 上一版继承基线定位 / 调用参数（约定 33 规划期基线显式传参）/ 输出路径约定 / 额外提示 / 项目级补充信号传递 / SKILL 路径占位符显式传参。**调用返回后的落盘核验归一 bash + 补充模式见同目录 `step-1-2.md`**。命令主体在进入 Step 1 时按序 Read 本片与 `step-1-2.md`。
>
> ⚠️ **权威性**：进入 Step 1 后，以本片 + `step-1-2.md` 为准逐项执行，不得凭命令主体骨架或记忆略过任一子步骤。
> ⚠️ **维护**：本文件与命令主体同属 template 自有、随脚手架下发；改动后同步 bundle 副本 `assets/aidp/flows/sprint-selftest/step-1-1.md`。理据/根因见同目录 `rationale.md`。

---

### Step 1：★ 调用 dev-manual-testcase 生成研发自测方案 + 自测用例

> 🛑 **进入本步骤前必须先输出下列"启动横幅"再调用 SKILL**，确保长任务下也能在终端看到本步骤被实际触发；横幅之后必须有 `Skill` 工具调用，否则视为跳过本步骤（违规）：
>
> ```
> ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
> 🚀 [Step 1] 启动 dev-manual-testcase SKILL（必跑，不可跳过）
>    - 输入：PRD=docs/requirements/{version}/研发需求/ + 详设=docs/design/detail/{version}/ + 研发执行计划=docs/plans/{version}/01_研发执行计划.md
>            + ★规划期基线(约定33强制)=产品提供PRD原文 docs/requirements/{version}/产品提供/ + 原型内容基线/设计令牌/字段处置对照表（见下「调用参数」）
>    - 输出 ①（SKILL 第零/第八步生成）：docs/testing/{version}/<SKILL 自定子目录>/00_索引.md
>                                  → 命令端事后整体归一到 docs/testing/{version}/研发自测/00_索引.md + 01_研发自测方案.md
>    - 输出 ②（SKILL 主流程生成，均带 NN_ 前缀，用例从 02_ 起）：单文件 02_全量自测用例.md / 02_增量自测用例.md；多文件 02_自测用例-总览.md + 03_<模块>.md…
>                                  → 命令端整体归一到 研发自测/（保留 SKILL 的 NN_ 前缀原名，不改名）
>    - SKILL使用有效qr_level；scripts仍含机器门/Critical最低自检，非Critical语义未授权为NOT_REQUESTED
>    - SKILL 第零步会**主动询问**研发自测方案（范围/环境/执行人/通过准则/缺陷跟踪）— 用户已在 prompt 中显式回答的项跳过，未回答的走默认值（详见 SKILL.md 第零步 0.3 默认值表）
> ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
> ```

使用 `Skill` 工具调用 `dev-manual-testcase`，由 skill 自主完成研发自测方案 + 自测用例生成 + 内置多维度独立 Agent 检查 + 当前有效qr_level内的最低生成自检，不额外启动未授权语义QR。**SKILL 内规则为单一信源**，命令端按 `reference/core-conventions.md` 约定 21 不复述、不修改，仅做编排和项目级补充。

> 详细规则查 `{{AIDP_HOME}}/skills/dev-manual-testcase/SKILL.md`；命令端只负责传入路径上下文 + 输出位置 override。

**前置：定位「上一版本继承基线」**（本版未显式指定环境/账号时，SKILL 方案「环境」段沿用上一版；与 Step 3 同一 SemVer 扫描，此处只为把基线路径**喂给 SKILL 作输入**）：

```bash
CUR_V="{version}"
PREV_TEST_V=""
for d in $(ls -d docs/testing/V*/ 2>/dev/null | sed -E 's#.*/(V[^/]+)/#\1#' | sort -V); do
  [ "$d" = "$CUR_V" ] && continue
  [ "$(printf '%s\n%s\n' "$d" "$CUR_V" | sort -V | head -1)" = "$d" ] || continue   # 只留 < 当前版本
  [ -f "docs/testing/$d/研发自测/01_测试环境与账号.md" ] && PREV_TEST_V="$d"           # 取最近一个已有配置的旧版本
done
if [ -n "$PREV_TEST_V" ]; then
  echo "继承基线：docs/testing/$PREV_TEST_V/研发自测/01_研发自测方案.md（环境段）+ 01_测试环境与账号.md → 传给 SKILL 作本版环境/账号继承源"
else
  echo "无上一版继承基线（首版）→ SKILL 走第零步默认值 / 命令端 Step 3 fresh 生成"
fi
```

> 自测生成前按 `{{AIDP_HOME}}/reference/SKILL编排层接入.md` 得出有效QR_LEVEL并显式传给SKILL；返回后用同档parse-handoff核既有移交块。
>
> ★ **带编排层规模入参时**（`--prd-presence-table` / `--module-case-cap` / `--matrix-scope` / `--module-kind` / `--plan-ref-mode`，只由 `/version` 传）：收到哪个就把对应 SKILL 入参**原样**写进调用参数（映射见 `SKILL编排层接入.md` 第一节），没收到的 ⛔ 不补。
> **`--plan-ref-mode=deferred` 时**：执行计划正与本命令并行生成（可能不存在或写到一半）——下方横幅与信号块里的「研发执行计划」行**整行删掉**，
> 改写 `plan_ref_mode=deferred：不读执行计划，「研发执行计划来源」写 ⟨PLAN-REF:REQ-xxx⟩ 占位符，由 /version 回填`；「调用参数」的执行计划路径同样不传。

**调用参数**（按 SKILL 输入要求传入路径上下文）：
- **★ 需求规模档位（`--scale=S|M|L`，缺省 L）**：随 prompt **显式**传 `scale=<档位>` 给 SKILL（SKILL「需求规模档位」段接收，按档伸缩用例数基线；档位只伸缩产出规模、不放松任何 Critical 硬门）。档位来源：本命令 `--scale=` 入参 → `/version` Step 2.4.1.5 自动判档 → 均无则 L。**同一档位须在 Step 2 硬门的 `check_case_stats.py --scale <档位>` 里再显式传一次**（不传脚本按 L 档跑、只判 20 条硬下限，S/M 档漏判）。
- **★ 跨版本环境/账号继承基线（本版未显式指定环境/账号 → 复用上一版；环境跨版本一般不变，避免每版重填/重问）**：把上一版本 `docs/testing/${PREV_TEST_V}/研发自测/01_研发自测方案.md`「环境」段 + `01_测试环境与账号.md`（前置 bash 定位）作为**继承基线**显式传给 SKILL——SKILL 生成本版「研发自测方案」的「环境」段时**直接沿用上一版**，除非本版 PRD `autopilot_decisions.deployment` 显式给了新环境（才以 PRD 为准）；`PREV_TEST_V` 为空（首版）则走 SKILL 第零步默认值。**与 Step 3「测试环境与账号」的「全量继承 + 加法式补充」是同一原则的两半**（Step 3 全量继承配置文件本体并追加本版新增、本参数继承 SKILL 方案「环境」叙述段），口径一致：默认沿用上版、本版只做补充，除非明确改/删。
- **PRD 路径**：`docs/requirements/{version}/研发需求/`（含 `01_研发需求.md`（历史裸 `00_研发需求.md` 兼容）或拆分的 `0?_*.md`）
- **详细设计路径**：`docs/design/detail/{version}/`（skill 按 glob 加载全部分册，含事实清单的"路径消费者点"以构造跨系统验证用例）
- **研发执行计划路径**：`docs/plans/{version}/01_研发执行计划.md`（历史裸 `00_研发执行计划.md` 兼容；作为自测用例的追溯输入；增量 vs 全量由 prompt 描述驱动、分别产出 `02_增量自测用例.md` / `02_全量自测用例.md`，SKILL 无 mode 参数）
- **★ 规划期基线类文档 + PRD 原文（约定 33 强制输入，缺则 SKILL 无从消费、漏项/漏列/统计错测不出）**——把下列路径**显式**作为基线输入传给 SKILL，并笼统标注"这些是基线类文档、须为其中每个『实现』项逐项生成可验证断言用例"（约定 21 只传路径 + 笼统说明，不复述 SKILL 用例族机制）：
  - **PRD 原文**：`docs/requirements/{version}/产品提供/*.md`（**产品原始 PRD，与"研发需求"并列作独立基准**；用于 SKILL「PRD 原子条目存在性用例族」——以 PRD 原文为准、绕过研发需求层、引 PRD 行号，是唯一能捕获"设计本身漏项"的路径）
  - **原型内容基线**：`docs/design/detail/{version}/NN_原型内容基线.md`（约定 4；每个标「实现」的元素/交互态/操作流各生成一条断言用例，"标裁剪/延期仍存在"生成反向断言用例）
  - **设计令牌**：`docs/design/detail/{version}/NN_设计令牌.md`（约定 4 情形 B/C，如存在）
  - **字段处置对照表**：研发需求内「原型字段 → 处置」对照表（约定 4 三件套）+ **统计/汇总/计数/金额类字段**（据处置生成双源对账用例：页面取值 vs 等价 SQL 含软删/状态过滤，断言相等；DB 连接见 `step-3-2.md`「五、DB 连接」）
  - **表 E 语义变更→派生展示物影响清单**：研发需求内（约定 22 第三类；本版含语义/口径变更需求时存在）——供 SKILL「语义/口径变更类文案一致性用例族」为每个「改写」项生成正/反向文案断言（旧口径字样出现即判 Critical）
  - **文案落点表**：`docs/design/detail/{version}/` 详细设计内（约定 22 第三类，与表 E 配套）——文案改前/改后落点基线，缩小反向断言核对范围
  - **统计指标口径表**：`docs/design/detail/{version}/` 详细设计内（`dev-logic-architect` 检查项 34 产出的 8 列表），供 SKILL「含数字的页」用例族消费（约定39-R11/R12）；缺表的回退与待澄清登记归 SKILL
  - **渲染层归并声明表**：`docs/design/detail/{version}/` 详细设计内（`dev-logic-architect` 核心原则 29 / 检查项 37 产出的 5 列表），供 SKILL「含数字的页」用例族消费（约定39-R12）；缺表时 ⛔ 不得因上游没给就跳过该条，回退归 SKILL
  - **列表页数据量级与分页策略子表**：`docs/design/detail/{version}/` 详细设计内（`dev-logic-architect` 检查项 5 的子表），供 SKILL 列表页还原度模板消费（约定39-R13）；⛔ 无该表也不得跳过「大数据量加载」，回退归 SKILL
  - **上游调用日志与脱敏声明表**：`docs/design/detail/{version}/` 详细设计内（`dev-logic-architect` 检查项 35 产出的 6 列表），供 SKILL「日志可追溯」断言族消费（约定 40）；触发条件与「不适用 + 原因」口径归 SKILL
  - **同族增量项声明表**：`docs/design/detail/{version}/` 详细设计内（`dev-logic-architect` 核心原则 34 / 检查项 41 产出的 5 列表），供 SKILL 同族一致性用例消费；⚠️ 这是规划期唯一产出该表的地方，⛔ 不传 = 产出即沉睡（约定 33）；触发条件与不适用口径归 SKILL
  - > 上述均属约定 33「规划期基线 → 测试期消费入口」的命令层传参责任；未传 = 违反约定 33。

**输出路径约定**（命令端通过 prompt 显式传路径，以免 SKILL 按项目现有目录 `docs/test/`、`test/`、`tests/` 等自适应到别处）：
- **SKILL 产物根（真实契约，已 Read 核实 SKILL.md 输出目录节）**：SKILL 的输入只有路径占位符 `{测试文档目录}`，**没有项目名参数**——它把产物写到 `{测试文档目录}/{项目名}/`，子目录名由 SKILL 自定。命令端因此只传 `{测试文档目录}=docs/testing/{version}/`，**不发明 `{项目名}`**；本次产物由 step-1-2 按「调用前时间锚」在版本目录内定位（见 step-1-2）。
- **★ 分路入参（fresh 与补充互斥，只能二选一）**：
  - **fresh**（无 `--supplement`）：入参 `{测试文档目录}=docs/testing/{version}/`；SKILL 产出的子目录由 step-1-2「Step 1 落盘核验 + 主归一块」归一进 `研发自测/`。
  - **补充**（`--supplement={NN}`）：入参同上，并在 prompt 追加「补充模式」与**只读基线** `docs/testing/{version}/研发自测/`（原 00_索引 / 01_方案 / 用例册）；SKILL 仅输出增量用例。归一只走 step-1-2「补充模式归一块」：增量平铺续编为 `研发自测/<NN>_<主题>.md`（NN = 现存最大 +1），索引仅追加登记行，已有方案/用例/索引不被覆盖。
  - 两路都须先落时间锚 `memory/.aidp/selftest-run-{version}.start`，并把本次有效档位单行写入 `memory/.aidp/selftest-qr-{version}.level`（取值 scripts|critical|full；补充块从该文件取回后用作 `--expect-level`，缺失即停）。
- **目标目录**：
- **单文件用例名**：`02_全量自测用例.md` / `02_增量自测用例.md`（遵 SKILL「同目录所有文件一律带 NN_ 前缀」铁律；`00_` 索引、`01_` 方案）
- **多文件拆分（skill 自身触发 — >40 用例或 >800 行/60KB）**：
  - `02_自测用例-总览.md`（用例总览主文档，**保留 SKILL 原名**；本目录导航锚 = SKILL 第八步收尾产出的 `00_索引.md`，方案在 `01_`，用例总览在 `02_`）
  - `03_<模块>.md`、`04_<模块>.md`…（业务模块用例，SKILL 从 `03_` 起编号）
  - 跨系统验证清单为 `98_跨系统验证清单.md`（skill 默认即 `98_`；`99_` 留给待澄清问题清单）

**额外提示**（命令端在调用 prompt 中说明）：
- 用例**不**包含接口/SQL 等代码级动作；用例之间共享登录态，按"测试套件"组织
- 让 skill 读 `docs/design/detail/{version}/*事实清单.md` 的「路径消费者点」表 + 反代/部署清单，把第三方系统（SSO 统一认证 / IM / 邮件 / Nginx 等）的"对方系统现象"显式写入用例
- skill 内部多维度检查会自动校验（覆盖率/一致性/拆分/待澄清等，详见 SKILL.md 单一信源），命令端不复述具体维度

**★ 项目级补充 — 信号传递（精简，按约定 21）**：

```
【项目级补充 — 信号传递】

本次调用为 /version 串联场景或独立调用，**上游来源齐全**：
- 研发需求：docs/requirements/{version}/研发需求/*.md（已产出）
- 详细设计：docs/design/detail/{version}/*.md（已产出）
- 原型代码：docs/prototype/{version}/code/（含 .jsx/.vue/.html 等）
- 研发执行计划：docs/plans/{version}/01_研发执行计划.md（由 /sprint-plan 生成，前置检查已确认，必读）
- 研发自测产物范式：SKILL 产出 00_索引.md（专职索引）+ 01_研发自测方案.md（方案）+ 用例从 02_ 起（03_ 起模块拆分），命令端按此归一
- 测试环境/账号：本版本 PRD 未显式指定环境/账号时，研发自测方案「环境」段**直接沿用上一版本**继承基线（`docs/testing/${PREV_TEST_V}/研发自测/01_研发自测方案.md`「环境」段 + `01_测试环境与账号.md`，见上方「前置：定位继承基线」+「调用参数」首条）——环境/账号跨版本一般不变，不重问不重填；本版新增系统/角色/URL **追加补充**、明确改/删才变更，未提及的一律沿用上版；`PREV_TEST_V` 为空（首版）走默认值。与 Step 3「测试环境与账号」的「全量继承 + 加法式补充」同口径

SKILL 内置规则单一信源（命令端按约定 21 不复述，不写死行数）：测试套件结构 + 头部上游引用 + 自测方案对齐与引用闭环 + 用例格式四要素，均由 SKILL 内置多条硬核回检脚本把关（脚本清单与判定逻辑详见 SKILL.md）。
```

命令端把上述 prompt 作为「调用约束」原样追加到 SKILL 调用的 system prompt 末尾。SKILL QR 通过后，命令端在 Step 2 用 bash grep 兜底核验（详见 Step 2 硬门）。

**★ SKILL 路径占位符显式传参**：`dev-manual-testcase` 输出路径含占位符 `{测试文档目录}/{项目名}/`，**禁止让 SKILL 自动推断根目录**——显式传 `{测试文档目录}=docs/testing/{version}/`（{项目名} 由 SKILL 自定，命令端不传；调用前必先落时间锚 `memory/.aidp/selftest-run-{version}.start`，见 step-1-2）（SKILL 会按项目现有目录自适应，不传即可能落到别处；映射表见 `docs/init/06` §2.5.7）。
