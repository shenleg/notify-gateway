// Gitea 原生 Webhook 的常用规范化字段与虚构 Push 示例，用于接入说明。
const ruleFields = {
  repository: '仓库完整名称，例如 team/demo；适用于各类 Gitea 事件',
  branch: 'Push 的分支名，不含 refs/heads/；标签 Push 不提供分支名',
  actor: '触发事件的 Gitea 账号',
  'data.ref': 'Push 的完整引用，例如 refs/heads/main 或 refs/tags/v1.0',
  'data.pull_request.source_branch': 'PR 的源分支',
  'data.pull_request.target_branch': 'PR 的目标分支',
  'data.author': 'Issue 或 PR 作者账号；不等于本次操作人',
  'data.assignees': 'Issue 当前被指派人账号列表，不是本次新增名单',
  'data.reviewer': '独立评审请求中的被请求评审人账号',
  'data.mentions': '普通评论中被提及的个人账号列表',
};

const before = 'a'.repeat(40);
const after = 'b'.repeat(40);

/** 按规范化事件路径提供 Gitea 接入参考；示例不含真实配置或凭据。 */
export const giteaReference = {
  events: {
    'gitea.push': '代码推送',
    'gitea.pull_request.opened': 'PR 创建',
    'gitea.pull_request.closed': 'PR 关闭（未合并）',
    'gitea.pull_request.reopened': 'PR 重新打开',
    'gitea.pull_request.merged': 'PR 合并',
    'gitea.pull_request.review_requested': '请求评审',
    'gitea.pull_request.review_request_removed': '撤销评审请求',
    'gitea.pull_request.review_approved': '评审批准',
    'gitea.pull_request.review_rejected': '评审要求修改',
    'gitea.pull_request.review_comment': '评审仅评论',
    'gitea.pull_request.comment': 'PR 普通评论',
    'gitea.issue.opened': 'Issue 创建',
    'gitea.issue.closed': 'Issue 关闭',
    'gitea.issue.assigned': 'Issue 指派',
    'gitea.issue.comment': 'Issue 普通评论',
  },
  rule_fields: ruleFields,
  template_variables: {
    ...ruleFields,
    type: '规范化事件类型',
    'data.head_commit.message': 'Push 中最新提交的说明',
    'data.pull_request.number': 'PR 编号',
    'data.pull_request.title': 'PR 标题',
    'data.pull_request.html_url': 'PR 页面链接',
    'data.issue.number': 'Issue 编号',
    'data.issue.title': 'Issue 标题',
    'data.issue.html_url': 'Issue 页面链接',
    'data.review.content': '评审内容；与普通评论区分',
    'data.comment.body': '普通评论正文',
  },
  example: {
    type: 'gitea.push',
    event_id: 'push:sample',
    source_id: 'example-gitea',
    actor: 'alice',
    repository: 'team/demo',
    branch: 'main',
    occurred_at: null,
    data: {
      repository: { id: 71, full_name: 'team/demo', default_branch: 'main' },
      sender: { login: 'alice', full_name: null },
      pusher: { login: 'alice', full_name: null },
      ref: 'refs/heads/main',
      before,
      after,
      head_commit: { message: '修复启动', timestamp: '2026-12-10T12:00:00+08:00' },
      commits: null,
    },
  },
};
