"""Gitea 生命周期内置示例：共享事件标识，按操作分别保存管理员显式选择的绑定。"""

import sqlite3

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from . import gitea
from .config_schema import ConfigError

admin = APIRouter(prefix='/rules/gitea')

# 以精确的业务类型关联中文示例，不根据兼容事件分组或消息内容猜测操作。
EXAMPLES = {
    gitea.PR_OPENED: 'PR 创建',
    gitea.PR_CLOSED: 'PR 关闭',
    gitea.PR_REOPENED: 'PR 重新打开',
    gitea.PR_MERGED: 'PR 合并',
    gitea.ISSUE_OPENED: 'Issue 创建',
    gitea.ISSUE_CLOSED: 'Issue 关闭',
    gitea.ISSUE_ASSIGNED: 'Issue 指派',
}


class _Binding(BaseModel, extra='forbid', str_strip_whitespace=True):
    enabled: bool = Field(default=False, strict=True)
    source_id: str = ''
    repository: str = ''
    channel_id: str = ''


class _Rules(BaseModel):
    rules: dict[str, _Binding]


def validate_config(value: dict) -> None:
    """核对示例配置 value 的类型与操作；通过时无返回值，未知操作或非法字段抛出 ValueError。"""
    if _Rules(rules=value).rules.keys() - EXAMPLES.keys():
        raise ValueError('未知 Gitea 示例')


def check_bindings(config: dict, db: sqlite3.Connection) -> None:
    """检查 config 中启用的示例，不查询事务 db；成功无返回值，缺少绑定抛出 ConfigError。"""
    for kind, item in config.get('gitea_rules', {}).items():
        rule = _Binding(**item)
        if not rule.enabled:
            continue
        if not any(s['id'] == rule.source_id and s['type'] == 'gitea' for s in config['sources']):
            raise ConfigError(f'gitea_rules.{kind}：请选择 Gitea 事件源')
        if not rule.repository:
            raise ConfigError(f'gitea_rules.{kind}：请填写仓库全名')
        if not any(c['id'] == rule.channel_id and c['type'] == 'webhook' for c in config['channels']):
            raise ConfigError(f'gitea_rules.{kind}：请选择出站 Webhook 实例')


def evaluate(event: dict, config: dict) -> tuple[str | None, str]:
    """按 config 匹配 event 的示例绑定，返回渠道标识或空值及原因；非法配置抛出 ValueError。"""
    kind = event['type']
    rule = _Binding(**config.get('gitea_rules', {}).get(kind, {}))
    if not rule.enabled or kind not in EXAMPLES:
        return None, '未匹配任何路由规则'
    for field, label in [('source_id', '事件源'), ('repository', '仓库')]:
        if event.get(field) != getattr(rule, field):
            return None, f'{EXAMPLES[kind]}：{label}不匹配'
    return rule.channel_id, f'命中{EXAMPLES[kind]}'


def render(event: dict) -> str:
    """用已匹配的 event 生成示例正文；脱敏对象不展开，非示例或缺少公共字段抛出 KeyError。"""
    kind = event['type']
    text = f"【{EXAMPLES[kind]}】{event['actor']} · {event['repository']}"
    data = event['data']
    # 管理员可将整个业务对象标为敏感；不能因脱敏占位符中断同批事件的处理。
    if not isinstance(data, dict):
        return text
    item = data.get('pull_request') or data.get('issue')
    if not isinstance(item, dict):
        return text
    text += f" #{item['number']} {item['title']}"
    if kind == gitea.ISSUE_CLOSED:
        text += f"\n创建人：{data['author']}"
    elif kind == gitea.ISSUE_ASSIGNED:
        accounts = data['assignees']
        names = '、'.join(accounts) if isinstance(accounts, list) else accounts
        text += f"\n当前被指派人：{names or '未提供'}"
    return f"{text}\n{item['html_url']}"


@admin.get('')
def _examples(request: Request):
    saved = request.app.state.store.read_config().get('gitea_rules', {})
    return [{'type': kind, 'name': name, 'rule': _Binding(**saved.get(kind, {}))}
            for kind, name in EXAMPLES.items()]


@admin.put('/{kind}')
def _save(request: Request, kind: str, rule: _Binding):
    if kind not in EXAMPLES:
        raise HTTPException(422, '未知 Gitea 示例')
    store = request.app.state.store
    with store.transaction() as db:
        config = store.read_config()
        bindings = config.setdefault('gitea_rules', {})
        previous = bindings.get(kind, {}).get('enabled', False)
        bindings[kind] = rule.model_dump()
        action = 'rule.enable' if rule.enabled else 'rule.disable'
        store.audit(db, request.state.actor, action if previous != rule.enabled else 'rule.update')
        store.write_config(config)
    return rule
