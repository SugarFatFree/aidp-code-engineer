<!-- 本文件是 `/version` 发布路径 Step 3.4.4「失败处置」的执行分片，由 `release-7.md` 指向。 -->

> ⚠️ **权威性**：以本文件为准逐项执行，不得凭命令主体骨架或记忆略过任一子步骤 / 硬门。
> ⚠️ **理据**：见同目录 `rationale.md`。

# /version 发布路径 · Step 3.4.4 失败处置

> ⛔ **本步写的 `docs/audit/{version}/发布欠账.md` 必须落库**：3.4.1 的提交发生在**本步之前**，
> 故本步新写入的欠账**赶不上那一笔**——不补一次提交，`git status` 会留一个 untracked 文件，
> 换台机器 clone 或任何一次 `git clean` 就连本地都不剩，而 `--finalize-docs` / `--rebuild-baseline`
> 都以「开始先读发布欠账.md」为驱动。**本步任何一条欠账写完后立即**：
>
> ```bash
> # 版本必须来自本次 /version 入参；current-version 是测试选版，不能作为发布兜底。
> VERSION="{version}"
> case "$VERSION" in ""|*'{'*|*'/'*|*'\'*|.|..) echo "⛔ 缺少有效发布版本上下文" >&2; exit 2;; esac
> DEBT_FILE="docs/audit/$VERSION/发布欠账.md"
> DEBT_STATUS=$(git --literal-pathspecs status --porcelain -- "$DEBT_FILE") || exit "$?"
> if [ -n "$DEBT_STATUS" ]; then
>   git --literal-pathspecs add -- "$DEBT_FILE" || exit "$?"
>   git --literal-pathspecs commit --only -m "docs($VERSION): 登记发布欠账" -- "$DEBT_FILE" || exit "$?"
> fi
> ```

> 本文件承接 `release-7.md`（3.4.1 提交 / 3.4.2 打 tag / 3.4.3 推送）。
> **进入本步的前提**：3.4.3 的推送或 tag 动作出现失败/冲突。
> 当前分支可能已推送成功而 tag/版本分支失败，因此欠账始终独立提交，不 amend、不移动已发布 ref，不夹带其它暂存文件；欠账提交自身是否已推送另行如实记录。

- `git push` 因远端有新提交而拒绝 → 自动 `git pull --rebase origin <branch>` 一次再 push；rebase 冲突 → 中断并提示用户手动处理
- 网络/权限失败 → 报错并提示用户后续手动 `git push origin $TAG_NAME` **和 `git push origin $BRANCH_NAME`**，**不撤销本地 tag 与版本分支**（都已就位）
- 远端**已有同名 tag / 版本分支**（3.4.2 预检后被并发推入）→ 本次已授权的强推及 tag 保护降级已由 `release-7.md` 在同一执行块内完成；授权在首次 push 前经 `baseline_edit.py take release_force_authorized` 原子消费。本片**不得读历史授权位重新强推或删除 ref**。剩余失败登记发布欠账，重新发布需重新经过现有授权门。
- **★ tag 保护策略仍拒绝（含删除失败）** → 在 Step 3.6 报告显式标注「远端 tag 受保护、推送失败，需人工处置」，保留失败证据并登记欠账；**绝不静默留下“本地 tag 与远端不一致”**。网络或权限失败不等于可以无授权删除远端 tag。
- **★ tag 成功但版本分支创建/推送失败**（或反之）→ 不回滚已成功的一方，终端 WARN 提示手动补齐缺失的一方（`git branch $BRANCH_NAME && git push origin $BRANCH_NAME`），并在报告里标注

输出按本次 Git 返回值与 `release_push_failed` 逐 ref 列出「已推送 / 失败 / 未创建」，并给出具体补跑命令；失败不代表远端 ref 必然不存在，不改写为成功。

> **仍有失败则停止本次发布**：保留欠账与失败状态，不执行 Step 3.5 的「已发布」写回和历史归档，不输出发布成功。重试沿原发布版本上下文回到 3.4.3，全部推送成功并清除失败状态后，才进入 `release-7b.md` 的 Step 3.5 / 3.6。
