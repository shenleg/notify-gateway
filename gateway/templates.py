"""内置中文推送模板，只负责展示，不参与规则求值或发送。"""


def render(event: dict) -> str:
    """从已匹配的事件生成中文正文；提交说明可缺失，缺少公共业务字段抛出 KeyError。"""
    text = f"{event['actor']} 向 {event['repository']} 的 {event['branch']} 分支推送了代码"
    data = event['data']
    commit = data.get('head_commit') if isinstance(data, dict) else None
    message = commit.get('message') if isinstance(commit, dict) else None
    return f'{text}\n{message}' if message else text
