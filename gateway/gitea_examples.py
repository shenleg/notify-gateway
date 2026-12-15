"""Gitea 生命周期示例的中文名称与正文，供通用模板注册表加载。"""

from . import gitea

EXAMPLES = {
    gitea.PR_OPENED: 'PR 创建',
    gitea.PR_CLOSED: 'PR 关闭',
    gitea.PR_REOPENED: 'PR 重新打开',
    gitea.PR_MERGED: 'PR 合并',
    gitea.ISSUE_OPENED: 'Issue 创建',
    gitea.ISSUE_CLOSED: 'Issue 关闭',
    gitea.ISSUE_ASSIGNED: 'Issue 指派',
}


def template_examples() -> list[dict]:
    """返回按精确事件类型绑定的只读中文模板定义；不读配置或访问事件源。"""
    examples = []
    for kind, name in EXAMPLES.items():
        item = 'pull_request' if kind.startswith('gitea.pull_request.') else 'issue'
        path = f'data.{item}'
        # 整个业务对象可能被脱敏，仍保留事件摘要，不把脱敏字段作为必填模板变量。
        body = f'【{name}】{{{{ actor }}}} · {{{{ repository }}}}'
        body += '{% if ' + path + '.number | default("") %}'
        body += f' #{{{{ {path}.number }}}} {{{{ {path}.title }}}}'
        if kind == gitea.ISSUE_CLOSED:
            body += '\n创建人：{{ data.author | default("未提供") }}'
        elif kind == gitea.ISSUE_ASSIGNED:
            body += '\n当前被指派人：{{ data.assignees | join("、") | default("未提供") }}'
        body += f'\n{{{{ {path}.html_url }}}}{{% endif %}}'
        examples.append({'id': kind.replace('.', '-').replace('_', '-'), 'name': name,
                         'event_type': kind, 'body': body, 'subject': name})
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
        body += f'\n#{{{{ {path}.number }}}} {{{{ {path}.title }}}}\n{{{{ {path}.html_url }}}}{{% endif %}}'
        body += '\n\n{{ data.comment.body | default("") }}'
        examples.append({'id': kind.replace('.', '-').replace('_', '-'), 'name': name,
                         'event_type': kind, 'body': body, 'subject': name,
                         'target_field': 'data.mentions', 'channel_type': 'smtp'})
    return examples
