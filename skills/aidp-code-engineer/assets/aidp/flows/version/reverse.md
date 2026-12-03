# /version --reverse：反向整理历史版本文档（执行分片）

> 已有代码、缺规划期文档的项目，给**已经发生过的版本**补一套需求 / 设计 / 计划 / 测试文档。
> 本分片是 `commands/version.md`「`--reverse` 反向整理短路」的完整步骤；进入短路后第一动作 = Read 本片，逐项执行。
> 确定性部件全在 `{{AIDP_HOME}}/scripts/version_reverse.py`（版本边界 / 导航 / 证据校验），不靠自觉。

## 不变式（全程有效）

1. **只做事后整理**：文档是据代码与提交历史写的，不是规划期产物。每份文档**首段原样写入**下面这一行（与 `commit_gate.py` 豁免「疑似绕过约定 22」是同一标记，改字即失去豁免）：

   > 据代码与提交历史反向整理，非规划期产物

2. **用例结果恒为「未执行」**：反向整理没有执行过任何测试，⛔ 不得写「通过 / 失败 / PASS」，也不得据提交信息推断测试结果。依据不足的字段写「待确认」。
3. **有证据才写**：只写能在窗口内的代码 / 提交里找到依据的事实；类名、文件路径必须真实存在（`check` 会逐个核）；业务意图、验收标准没有依据就写「待确认」，⛔ 不推测。
4. **不碰规划与发布状态**：不创建 Sprint、不写 `progress.md` / 版本历史 / baseline / `internal_released_at`、不打 tag、不建版本分支、不改代码。
5. **不覆盖规划期产物**：目标文件已存在且头部**没有**反向整理标注 → 视为规划期产物，跳过并在报告列出，⛔ 不改写；带标注的可刷新。
6. **不抄凭据**：口令 / 令牌 / 密钥写成 `${ENV_NAME:示例值}` 或「待确认」。项目性质 `internal` 时 `check` 只降为 INFO，仍不鼓励抄。
7. **默认行为不受影响**：未带 `--reverse` 的 `/version` 走原规划 / 发布流程，本片不加载。

## R0：前置与互斥

- `--reverse` 与规划 flags（`--force-replan` / `--repair-planning` / `--fast` / `--scale` / `--qr-level` 等）及发布类 flags（`--release` / `--no-tag` / `--finalize-docs` / `--rebuild-baseline` / `--full-rebuild`）同传 → 在任何改写前报参数冲突。
- `python3 {{AIDP_HOME}}/scripts/vcs.py mode` ≠ `git` → fail-closed 退出并报告 `unsupported:vcs-disabled`（没有提交历史就没有边界与证据）。
- 边界参数只认二选一：`--from-tag T --to-tag T`，或 `--since YYYY-MM-DD --until YYYY-MM-DD`；都不给时取该版本自己的 tag。

## R1：解析版本边界（版本边界按 git tag 或提交日期）

```bash
python3 {{AIDP_HOME}}/scripts/version_reverse.py --root . window --version {version} [--from-tag T --to-tag T | --since D --until D] --json > /tmp/reverse-window-{version}.json
```

- 退出 **0**：采用 `commits[]`；`boundary_source` 为 `tag`（`from_ref..to_ref`，起点缺省取更低版本的最近 tag，再缺则从首个提交）或 `date`（提交日期，`--until` 含当天）。
- 退出 **2**（缺 tag 且没给日期 / tag 不存在 / 参数冲突）：交互式用 `AskUserQuestion` 问用户给边界（<!-- ask-whitelist: ignore 反向整理不是发布路径，缺边界属一次性必要输入 -->）；`--unattended` 下**停止并报告**，⛔ 不猜边界。
- 退出 **1**（窗口内无提交）：停止，报告「无依据可整理」。
- 窗口 `truncated: true`（>500 个提交）：按目录 / 模块分批取证，报告里写明覆盖范围。

## R2：取证与撰写

取证只读：对窗口内提交 `git log` / `git show --stat` / 必要的 `git diff`，并读窗口末态的相关代码。每个版本写四类文档（已存在且无标注的跳过，见不变式 5）：

| 文档 | 落点 | 内容要点 |
|---|---|---|
| 需求说明 | `docs/requirements/{version}/反向整理-需求说明.md` | 本版本实际交付的能力清单（按提交归并到功能点），每条附依据（提交短 SHA / 文件）；业务背景、验收标准无依据写「待确认」 |
| 详细设计 | `docs/design/detail/{version}/反向整理-详细设计.md` | 模块 / 接口 / 表结构的实际形态（类名、路径、端点、DDL 变更），逐项可在仓库中核到 |
| 迭代回顾 | `docs/plans/{version}/反向整理-迭代回顾.md` | 按提交归并的任务清单与时间线（取窗口首尾提交日期），⛔ 不虚构 Sprint / 工时 |
| 测试用例 | `docs/testing/{version}/反向整理-测试用例.md` | 据实现反推的用例表，列：编号 / 用例 / 依据 / **执行结果**；结果列只能是「未执行」或「待确认」 |

**★ 只写「现状」，不把「代码没做的事」写成「禁止」**：据代码反推的文档里，逆向只写「现状」（「当前未实现 X」），「禁止 / 不得」类措辞须带 用户确认或规范的行内来源标记（决策还须 ADR 编号，格式按来源详规），无来源降级为「当前未实现」，⛔ 不进架构约束与 ADR；「应用会 / 不会自动做某事」须有 `〔来源：代码|测试 …〕` 依据；外部资源（桶 / 队列 / 目录 / 表与初始行 / 定时任务）另成「外部资源依赖表」，「资源必须预先存在」作待确认风险上浮用户（全文 `{{AIDP_HOME}}/reference/来源标记与外部资源依赖.md`）；生成后跑 `python3 {{AIDP_HOME}}/scripts/check_constraint_provenance.py`。

文档第一段 = 上面的标注行。引用代码时用反引号包裹类名 / 路径（如 `UserService`、`code/backend/app/src/Foo.java`），这是 `check` 核对存在性的对象。

## R3：导航 README（新建历史版本目录时补）

```bash
python3 {{AIDP_HOME}}/scripts/version_reverse.py --root . nav --version {version} --create-dirs --json
```

为 `docs/{requirements,design/detail,plans,testing}/{version}/` 补带反向整理标注的导航 README；目录已有 `00_索引.md`（约定 15）时不并存、并清理本脚本此前生成的 README；已有的结构性 README 不改，缺提及时输出 `hints[]` 供人工补一行。文档写完后**再跑一次**（刷新文件清单）。

## R4：证据校验（提交前必过）

```bash
python3 {{AIDP_HOME}}/scripts/version_reverse.py --root . check --version {version} --json
```

| 代码 | 含义 | 处置 |
|---|---|---|
| `NO_BANNER` | 文档头部缺反向整理标注 | 补标注行 |
| `RESULT_VALUE` | 测试结果列不是「未执行 / 待确认」 | 改回「未执行」 |
| `MISSING_REF` | 引用的类 / 文件在仓库中不存在 | 删除该引用，或改写为「待确认」 |
| `CREDENTIAL` | 疑似真实凭据（`internal` 项目降为 INFO） | 改为 `${ENV_NAME:示例值}` / 「待确认」 |

退出 **1** → 按表修文档后重跑，最多 3 轮；仍有 ERROR 则**不提交**，如实报告剩余项。退出 **0** 才进 R5。

## R5：提交

- `git commit` 前跑 `commit_gate.py --quiet`（约定 24，无需 execution-context）；反向整理文档因带标注，不触发「疑似绕过约定 22」。
- `git add` 上述四类版本目录 + commit，消息 `docs({version}): 据代码与提交历史反向整理`；用户明确要求才推送本分支。**绝不打 tag、不推 tag、不建版本分支。**

## R6：完成播报

打印：边界（来源与起止）+ 窗口提交数、新建 / 刷新 / 跳过（含已有规划期产物）的文档清单、`check` 结果（ERROR / INFO 数与项目性质）、仍写「待确认」的字段数。
