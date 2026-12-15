"""内置中文推送与通用事件摘要模板，只负责展示，不参与规则求值或发送。"""


PUSH = 'gitea-push'
SUMMARY = 'event-summary'
BUILTINS = (PUSH, SUMMARY)


def render(event: dict, template_id: str = '') -> str:
    """用 template_id 渲染事件正文，空标识按事件类型选用内置模板；缺少所需字段抛出 KeyError。"""
    if template_id == SUMMARY or event['type'] != 'gitea.push':
        return f"{event['type']} · {event.get('actor') or '未知操作人'} · {event['event_id']}"
    text = f"{event['actor']} 向 {event['repository']} 的 {event['branch']} 分支推送了代码"
    data = event['data']
    commit = data.get('head_commit') if isinstance(data, dict) else None
    message = commit.get('message') if isinstance(commit, dict) else None
    return f'{text}\n{message}' if message else text
