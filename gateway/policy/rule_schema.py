"""定义路由规则和管理请求的结构，并校验规则的配置引用。"""

import sqlite3

from pydantic import BaseModel, Field, JsonValue

from gateway.runtime.config_schema import ConfigError
from . import conditions, templates
from .targets import DynamicPerson, FixedPerson, GroupChat


class PushRule(BaseModel, extra='forbid', str_strip_whitespace=True):
    """按来源、仓库全名和分支绑定出站实例；返回规范化表单，字段错误抛出 ValidationError。"""

    enabled: bool = Field(default=False, strict=True)
    source_id: str = ''
    repository: str = ''
    branch: str = 'main'
    channel_id: str = ''
    template_id: str | None = None


def _validate_push_rule(rule: PushRule, config: dict) -> None:
    templates.resolve(config, rule.template_id)
    if not rule.enabled:
        return
    if not any(s['id'] == rule.source_id and s['type'] == 'gitea' for s in config['sources']):
        raise ValueError('请选择 Gitea 事件源')
    if not rule.repository or not rule.branch:
        raise ValueError('请填写仓库全名和分支')
    if not any(c['id'] == rule.channel_id and c['type'] == 'webhook' for c in config['channels']):
        raise ValueError('请选择出站 Webhook 实例')


class Rule(BaseModel, extra='forbid'):
    """由来源、事件类型、筛选条件和投递选项构造一条规则；非法字段抛出 ValidationError。"""

    id: str = Field(pattern=r'^[\w.-]+$', max_length=128)
    enabled: bool = Field(default=False, strict=True)
    source_id: str = Field(pattern=r'\S')
    event_type: str = Field(pattern=r'\S')
    conditions: dict | list[dict] = Field(default_factory=list)
    channel_ids: list[str] = Field(min_length=1)
    template_id: str = ''
    stop: bool = Field(default=False, strict=True)
    targets: list[FixedPerson | DynamicPerson | GroupChat] | None = Field(default=None, min_length=1)


def validate_config(items: list) -> None:
    """检查有序列表 items 的规则结构和标识；无返回值，错误抛出 ConfigError 或 ValidationError。"""
    if not isinstance(items, list):
        raise ConfigError('必须填写规则列表')
    seen = {'push_rule'}  # 首登示例参与同一条处理记录，保留独立标识。
    for i, item in enumerate(items):
        rule = Rule.model_validate(item)
        if rule.id in seen:
            raise ConfigError(f'[{i}].id：规则标识重复或已保留')
        seen.add(rule.id)
        try:
            conditions.validate(rule.conditions)
        except ConfigError as exc:
            raise ConfigError(f'[{i}].conditions：{exc}') from None


class _PastedEvent(BaseModel, extra='forbid'):
    source_id: str = Field(pattern=r'\S')
    type: str = Field(pattern=r'\S')
    event_id: str = Field(pattern=r'\S')
    occurred_at: str | None = None
    actor: str | None = None
    repository: str | None = None
    branch: str | None = None
    data: dict[str, JsonValue] = Field(default_factory=dict)


class Simulation(BaseModel, extra='forbid'):
    """接收待模拟的规则草稿和事件输入；字段不合法时抛出 ValidationError。"""

    rules: list[Rule]
    push_rule: PushRule | None = None
    trace_id: str | None = None
    event: _PastedEvent | None = None


class RuleTest(Simulation):
    """在模拟草稿上指定测试渠道与消息索引；字段不合法时抛出 ValidationError。"""

    target_channel_id: str = Field(pattern=r'\S')
    task_index: int = Field(ge=0, strict=True)


def check_bindings(config: dict, db: sqlite3.Connection) -> None:
    """核对 config 内规则与实例的绑定，不读取事务 db；失败抛出带分区的 ConfigError。"""
    sources = {s['id'] for s in config['sources']}
    channels = {c['id']: c['type'] for c in config['channels']}
    for i, item in enumerate(config.get('rules', [])):
        if item['source_id'] not in sources:
            raise ConfigError(f'rules[{i}].source_id：事件源不存在')
        if not channels.keys() >= set(item['channel_ids']):
            raise ConfigError(f'rules[{i}].channel_ids：渠道不存在')
        template_id = item.get('template_id')
        path = f'rules[{i}].template_id'
        try:
            template = templates.resolve(config, template_id)
        except templates.TemplateError as exc:
            raise ConfigError(f'{path}：{exc}') from None
        required_type = 'gitea.push' if template_id == 'gitea-push' else template.get('event_type')
        if required_type and item['event_type'] != required_type:
            raise ConfigError(f'{path}：模板不适用于此事件类型')
        # 个人示例不能退化成向固定端点广播，也不能改用与模板语义无关的目标。
        if channel_type := template.get('channel_type'):
            if any(channels[key] != channel_type for key in item['channel_ids']):
                raise ConfigError(f'rules[{i}].channel_ids：此示例只支持邮件渠道')
        if field := template.get('target_field'):
            targets = item.get('targets') or []
            if not targets or any(t['kind'] != 'dynamic_person' or t['field'] != field for t in targets):
                raise ConfigError(f'rules[{i}].targets：此示例的动态账号字段必须为 {field}')
    if 'push_rule' in config:
        rule = PushRule.model_validate(config['push_rule'])
        try:
            _validate_push_rule(rule, config)
        except ValueError as exc:
            raise ConfigError(f'push_rule：{exc}') from None
