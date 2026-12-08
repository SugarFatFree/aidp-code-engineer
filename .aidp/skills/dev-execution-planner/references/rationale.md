# 设计根因(Why)

> 本文件收录 `SKILL.md` 各规则背后的根因与实测数据。`SKILL.md` 正文只写现行行为;
> 想知道「为什么这样规定」时再读本文件,执行时不必加载。

## 需求规模档位(scale=S/M/L)

**根因:** 不分档时,无论需求大小都走满全套产出——实测「代码:文档 ≈ 9.4:1」,
一个只改两个页面的小需求也产出与大版本同规格的文档族,收益随需求变小而递减,成本却随产出量线性增长。

**由此得出的规则:** 编排层据 REQ 数 / 页面数 / 是否建表判档并随调用传入,S/M 档按档位裁剪产出;
缺省 = L(全套),保证未传档位的调用方行为不变。档位只裁「产出范围」,⛔ 不裁 Critical 判据与硬门。

## 脚本退出码约定

本 SKILL 全部 `check_*.py` / `scan_*.py` 一律:`0` = 通过或 N/A 跳过 / `1` = 检出违规 / `2` = 入参或环境错
(路径不存在、不可读、依赖缺失,并向 stderr 打印原因)。三条不可回退:

1. **严重度不占退出码**——分档一律读 `--json`;用 `2` 表示业务判错会与「入参错、修正参数后重跑、不计维度失败」撞码,
   最严重的违规反被静默放行。选 `2` 而非 `3`:Python `argparse` 自身对用法错就返回 2。
2. **`exists()` 与 `is_dir()` 必须分开判**——合并写会把「路径不存在」与「传入单个文件 = 合法 N/A」混为一谈,
   手滑写错路径即整档静默放行。
3. **有 N/A 跳过分支的脚本,`--json` 必须给出 `skipped: true` 等可区分标记**——否则「真通过」与「整档没跑」分不开。

## 已登记的已知缺口(部分已修)

(2026-11 已修)`analyze_third_party_progress.py` / `generate_third_party_checklist.py` 此前对「读不出 / 传目录」抛裸 traceback 且 `exit 1`(崩溃伪装成「检出违规」),现统一 `exit 2` + stderr 原因,回归见 `tests/test_unreadable_inputs.py`(不随包分发)。
同类修法:读失败 → 环境错 `exit 2`(检查门:拒绝在残缺样本上出结论;代码扫描类:部分不可读继续并把 `read_errors` 写进 `--json`),⛔ 绝不可静默计为通过。它们是分析工具、不是检查门,故不纳入 QR 派发。

(2026-12 已修)`scan_mock_data.py` 此前把读不出来的文件等价成「无 mock」(`except: return/continue`),`chmod 000` 一个含 mock 的文件即整轮 `rc=0` 假绿;同时它对 `DEV_MOCK`(本 SKILL 自己推荐的合规形态)零认知,会把 `flow-edge-cases.md` 情况 1 的推荐写法判 3 处 Critical。现两处均与姊妹 `code-verification-loop/scripts/scan_mock_data.py` 对齐:`read_errors[]` 进 `--json`、`passed` 同时要求「无违规且全可读」、有读失败且无违规 `exit 2`(1 优先于 2);`skipped` 由「扫到的代码文件数 == 0」判定(空扫不再报 `skipped:false`)、新增 `scanned_files`。**`DEV_MOCK` 豁免识别器(三字段齐全才豁免)刻意与 cvl 同构、只在 `--third-party-mode` 下生效** —— ⚠️ 首次修复曾把它写成无条件,结果在 planner 自己的 Phase 4「无普通 mock 残留」零残留闸门(不带标志)下对遗留 DEV_MOCK 静默放行,已订正。回归见 `tests/test_scan_mock_data_parity.py`(不随包分发;12 项,含**真跑 cvl 版逐 fixture 比对退出码**的一致性用例)。

(2026-12 已修 · 下游反馈 D1/D2/D4)继上条之后,**docstring 侧**同样出过问题:`scan_mock_data.py` 的模块 docstring 曾声称 DEV_MOCK 豁免「无条件生效」,而实现/本文件/cvl 姊妹副本都是「**仅** `--third-party-mode` 下生效」——照 docstring 改实现会让 Phase 4「无普通 mock 残留」闸门(不带标志)对遗留 DEV_MOCK 静默放行;docstring 现改为明写标志前提,并把 argparse 已有却漏列的 `--max-overdue-days` 补进用法与参数表。`check_task_granularity.py` / 三份 `check_doc_split.py` 的单文件分支曾对**任意**单文件放行(传 `.txt` → `skipped:true` + rc=0),而只含 `.txt` 的目录是 rc=2——同一类输入错两侧相反结论,现统一为「非 `.md` 单文件 → rc=2」。回归见 `tests/test_scan_mock_data_doc_contract.py`(不随包分发)、`tests/test_single_file_suffix_gate.py`(不随包分发)。

仍登记在案:`check_env_config.py` / `scan_aidp.py` 对不可读的源/配置文件仍是 `errors=ignore` + 跳过(`--probe-unreadable` 仍会报其假绿),未改。

## `mvn compile` 不是只编译

`stack-java-spring.md` 曾把 `mvn compile` 注释成「✅ 只编译,不打包」,那句话是错的:它会跑完
`generate-sources → … → process-resources → compile` 整条 lifecycle,绑在这些相上的插件(典型 `frontend-maven-plugin`
默认绑 `generate-resources`)全部执行,等于触发本 SKILL 明文严禁的完整前端构建。故现行写法是直调 goal 的
`mvn -q compiler:compile`,⛔ 别改回去。

## QR 维度索引表的「等级」「脚本可判」两列

这两列是后来为编排层 `qr_level` 分级派发补上的(此前只有「由谁判 / 脚本 / 接没接 / 裁剪档」)。
补列时立的约束:`qr_level=critical|scripts` 档只认这一列,⛔ 不在正文另写一份 Critical 清单——同一判据两份清单必然漂移。

## `scan_aidp.py` 的运行根识别顺序

只按「存在」取第一个候选时,一个只放了 `settings.json` 的 `.claude` 会抢在真正装了命令的 `.agents` 前面,
扫到的是空壳、输出却看着正常。故在「第一个存在者」之前加了「第一个含 AIDP 特征(`commands/` / `skills/` / `AIDP*.md`)者」,
再之前是显式入参、环境变量 `AIDP_HOME` 与脚本自身安装位置(装在哪个运行根下就扫哪个)。旧兼容名(不带斜杠写作 `".aidp"`)
仍排候选第一,保证旧项目缺省行为不变。命令清单只列 `commands/*.md`,不把 `settings*.json` / `CLAUDE.md` 这类配置文件当命令。
