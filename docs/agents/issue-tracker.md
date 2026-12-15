# Issue 跟踪：GitHub

本项目的需求、规格和任务统一存放在 GitHub Issues，使用 `gh` 操作。技能要求“发布到任务跟踪器”时创建 Issue；要求“获取相关任务”时读取对应的 Issue。

在仓库内运行 `gh`，由 Git 远程地址确定目标。每次会话首次创建 Issue 前，用 `gh repo view --json nameWithOwner` 确认目标是 `shenleg/notify-gateway`。若不一致，先向用户确认，避免误发到上游仓库或技能来源仓库。

## 常用操作

- 创建：`gh issue create --title "..." --body "..."`。多行正文使用 heredoc 配合 `--body-file -`。
- 读取：`gh issue view <number> --json number,title,body,labels,comments`。
- 查询：`gh issue list --state open --json number,title,body,labels,comments --jq '[.[] | {number, title, body, labels: [.labels[].name], comments: [.comments[].body]}]'`。按需调整 `--state` 和 `--label`。
- 评论：`gh issue comment <number> --body "..."`。
- 标签：`gh issue edit <number> --add-label "..."` 或 `--remove-label "..."`。分诊标签见 `docs/agents/triage-labels.md`。
- 关闭：先用 `gh issue comment` 说明原因，再执行 `gh issue close <number>`。对已关闭的 Issue 使用 `gh issue close --comment` 可能返回成功却不发布评论。

## 父子任务与阻塞关系

优先使用 GitHub 原生关系。以下命令中的 `<parent>`、`<child>` 和 `<blocker>` 表示 Issue 编号。旧版 `gh` 调用 API 时，请求体需要数字数据库 ID：用 `gh api repos/{owner}/{repo}/issues/<number> --jq .id` 获取，不能用 Issue 编号或 `node_id` 替代。

### 父子任务

- `gh` 2.94+：创建时使用 `gh issue create --parent <parent> ...`，或事后执行 `gh issue edit <parent> --add-sub-issue <child>`。
- 旧版：`gh api --method POST repos/{owner}/{repo}/issues/<parent>/sub_issues -F sub_issue_id=<child-db-id>`。
- 不支持子任务时，在子任务正文开头写 `Part of #<parent>`。

### 阻塞关系

- `gh` 2.94+：创建时使用 `gh issue create --blocked-by <n>,<n> ...`，或执行 `gh issue edit <child> --add-blocked-by <blocker>`。
- 旧版：`gh api --method POST repos/{owner}/{repo}/issues/<child>/dependencies/blocked_by -F issue_id=<blocker-db-id>`。
- 不支持原生依赖时，在被阻塞任务正文开头写 `Blocked by: #<n>, #<n>`，逐个检查所列任务的状态。

所有阻塞任务关闭后才能开始。用 `gh api repos/{owner}/{repo}/issues/<number> --jq .issue_dependencies_summary.blocked_by` 查询未关闭的阻塞任务数。使用 `gh issue view <number> --json blockedBy` 时，追加 `--jq '[.blockedBy.nodes[] | select(.state == "OPEN")] | length'` 排除已关闭的任务。

## PR 分诊

**PRs as a request surface: no.**

默认不将外部 PR 纳入需求分诊队列。Issue 和 PR 共用编号；只有 `#42` 这类编号时，先用 `gh pr view 42` 区分，若不是 PR 则使用 `gh issue view 42`。

仅在上述开关改为 `yes` 后，才对外部 PR 使用与 Issue 相同的标签和状态：

- 查询外部 PR：`gh api --paginate 'repos/{owner}/{repo}/pulls?state=open' --jq '.[] | select(.author_association | IN("OWNER","MEMBER","COLLABORATOR") | not) | {number, title, author: .user.login, author_association, labels: [.labels[].name]}'`。
- 阅读：分别执行 `gh pr view <number>`、`gh pr view <number> --comments` 和 `gh pr diff <number>`。非交互环境下，`--comments` 只输出评论。
- 评论、调整标签和关闭：使用 `gh pr comment`、`gh pr edit --add-label` / `--remove-label` 和 `gh pr close`。

## Wayfinding

`/wayfinder` 用一个地图 Issue 记录探索进度，用子任务跟踪具体工作。

- 地图：使用 `gh issue create --label wayfinder:map` 创建，正文保留 `Notes`、`Decisions so far` 和 `Fog` 三节。
- 子任务：关联到地图，按类型添加 `wayfinder:research`、`wayfinder:prototype`、`wayfinder:grilling` 或 `wayfinder:task` 标签。不支持子任务时，在地图正文维护任务清单，并在子任务开头写 `Part of #<map>`。
- 选取：按地图顺序选择第一个未关闭、未分配且没有未解决依赖的任务。原生关系可用时，执行 `gh api --paginate repos/{owner}/{repo}/issues/<map>/sub_issues --jq '.[] | select(.state == "open" and (.assignees | length) == 0 and .issue_dependencies_summary.blocked_by == 0) | "#\(.number) \(.title)"'`。使用正文清单时，按清单顺序核对负责人和 `Blocked by` 中的任务状态。
- 领取：将 `gh issue edit <number> --add-assignee @me` 作为领取任务时的首次写操作。
- 解决：先评论记录结论，再关闭任务，最后在地图的 `## Decisions so far` 下补充结论摘要及链接。
