"""主分支推送规则：管理绑定及默认关闭的中文示例。"""

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

admin = APIRouter(prefix='/rules')


class PushRule(BaseModel, extra='forbid', str_strip_whitespace=True):
    """按来源、仓库全名和分支绑定出站实例；返回规范化表单，字段错误抛出 ValidationError。"""

    enabled: bool = Field(default=False, strict=True)
    source_id: str = ''
    repository: str = ''
    branch: str = 'main'
    channel_id: str = ''


def validate_rule(rule: PushRule, config: dict) -> None:
    """核对 rule 对 config 的引用；通过时无返回值，缺少必要绑定时抛出 ValueError。"""
    if not rule.enabled:
        return
    if not any(s['id'] == rule.source_id and s['type'] == 'gitea' for s in config['sources']):
        raise ValueError('请选择 Gitea 事件源')
    if not rule.repository or not rule.branch:
        raise ValueError('请填写仓库全名和分支')
    if not any(c['id'] == rule.channel_id and c['type'] == 'webhook' for c in config['channels']):
        raise ValueError('请选择出站 Webhook 实例')


def evaluate(event: dict, config: dict) -> tuple[str | None, str]:
    """按 config 试算统一 event，返回命中渠道 ID 和原因；配置字段非法时抛出 ValidationError。"""
    rule = PushRule(**config.get('push_rule', {}))
    if not rule.enabled or event['type'] != 'gitea.push':
        return None, '未匹配任何路由规则'
    for field, label in [('source_id', '事件源'), ('repository', '仓库'), ('branch', '分支')]:
        if event[field] != getattr(rule, field):
            return None, f'主分支推送：{label}不匹配'
    return rule.channel_id, '命中主分支推送'


@admin.get('/push')
def _get(request: Request):
    config = request.app.state.store.read_config()
    return PushRule(**config.get('push_rule', {}))


@admin.put('/push')
def _save(request: Request, rule: PushRule):
    store = request.app.state.store
    with store.transaction() as db:
        config = store.read_config()
        try:
            validate_rule(rule, config)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        previous = config.get('push_rule', {}).get('enabled', False)
        action = 'rule.enable' if rule.enabled else 'rule.disable'
        store.audit(db, request.state.actor, action if previous != rule.enabled else 'rule.update')
        config['push_rule'] = rule.model_dump()
        store.write_config(config)
    return rule
