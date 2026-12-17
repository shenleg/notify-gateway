"""Gitea 生命周期与个人提醒示例，供通用模板库和规则草稿使用。"""

from gateway.ingress import gitea

# 历史事件可能没有分支字段；每侧独立渲染，保留上游提供的信息。
PR_BRANCH_LINES = (
    '{% if data.pull_request.source_branch | default("") %}\n源分支：{{ data.pull_request.source_branch }}{% endif %}'
    '{% if data.pull_request.target_branch | default("") %}\n目标分支：{{ data.pull_request.target_branch }}{% endif %}'
)


_EXAMPLES = (
    (gitea.PR_OPENED, 'PR 创建', None),
    (gitea.PR_CLOSED, 'PR 关闭', None),
    (gitea.PR_REOPENED, 'PR 重新打开', None),
    (gitea.PR_MERGED, 'PR 合并', None),
    (gitea.ISSUE_OPENED, 'Issue 创建', None),
    (gitea.ISSUE_CLOSED, 'Issue 关闭', None),
    (gitea.ISSUE_ASSIGNED, 'Issue 指派', None),
    (gitea.REVIEW_REQUESTED, '请求评审', 'data.reviewer'),
    (gitea.REVIEW_APPROVED, '评审批准', 'data.author'),
    (gitea.REVIEW_REJECTED, '评审要求修改', 'data.author'),
    (gitea.REVIEW_COMMENT, '评审仅评论', 'data.author'),
    (gitea.ISSUE_ASSIGNED, 'Issue 指派个人提醒', 'data.assignees'),
    (gitea.ISSUE_CLOSED, 'Issue 关闭个人提醒', 'data.author'),
)


def template_examples() -> list[dict]:
    """返回按精确事件类型绑定的中文模板及可选动态目标字段；不读配置或访问事件源。"""
    examples = []
    for kind, name, target in _EXAMPLES:
        item = 'pull_request' if kind.startswith('gitea.pull_request.') else 'issue'
        path = f'data.{item}'
        # 整个业务对象可能被脱敏，仍保留事件摘要，不把脱敏字段作为必填模板变量。
        body = f'【{name}】{{{{ actor }}}} · {{{{ repository }}}}'
        body += '{% if ' + path + '.number | default("") %}'
        body += f' #{{{{ {path}.number }}}} {{{{ {path}.title }}}}'
        if item == 'pull_request':
            body += PR_BRANCH_LINES
        if kind == gitea.ISSUE_CLOSED:
            body += '\n创建人：{{ data.author | default("未提供") }}'
        elif kind == gitea.ISSUE_ASSIGNED:
            body += '\n当前被指派人：{{ data.assignees | join("、") | default("未提供") }}'
        elif kind == gitea.REVIEW_REQUESTED:
            body += '\n被请求评审人：{{ data.reviewer | default("未提供") }}'
        body += f'\n{{{{ {path}.html_url }}}}{{% endif %}}'
        if kind in (gitea.REVIEW_APPROVED, gitea.REVIEW_REJECTED, gitea.REVIEW_COMMENT):
            body += '{% if data.review.content | default("") %}\n{{ data.review.content }}{% endif %}'
        key = kind.replace('.', '-').replace('_', '-')
        if target and item == 'issue':
            # 保留已有群公告示例和规则 ID；个人提醒另有独立模板和主题。
            key += '-personal'
        examples.append({'id': key, 'name': name, 'event_type': kind, 'body': body, 'subject': name,
                         **({'target_field': target} if target else {})})
    return examples + _comment_examples()


def _comment_examples() -> list[dict]:
    examples = []
    for kind, name, item in [
        (gitea.ISSUE_COMMENT, 'Issue 评论提及', 'issue'),
        (gitea.PR_COMMENT, 'PR 评论提及', 'pull_request'),
    ]:
        path = f'data.{item}'
        body = '{{ actor }} 在 {{ repository }} 中提到了你'
        body += '{% if ' + path + '.number | default("") %}'
        body += f'\n#{{{{ {path}.number }}}} {{{{ {path}.title }}}}'
        if item == 'pull_request':
            body += PR_BRANCH_LINES
        body += f'\n{{{{ {path}.html_url }}}}{{% endif %}}'
        body += '\n\n{{ data.comment.body | default("") }}'
        examples.append({'id': kind.replace('.', '-').replace('_', '-'), 'name': name,
                         'event_type': kind, 'body': body, 'subject': name,
                         'target_field': 'data.mentions', 'channel_type': 'smtp'})
    return examples
