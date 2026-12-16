"""将旧 YAML 的首登推送设置转换为普通路由，保留规则标识和原有顺序。"""

from pydantic import BaseModel, Field, ValidationError

from gateway.runtime.config_schema import ConfigError


class _LegacyPushRule(BaseModel, extra='forbid', str_strip_whitespace=True):
    enabled: bool = Field(default=False, strict=True)
    source_id: str = ''
    repository: str = ''
    branch: str = 'main'
    channel_id: str = ''
    template_id: str | None = None


def _bound_type(config, section, key):
    items = config.get(section)
    if isinstance(items, list):
        return next((item.get('type') for item in items if isinstance(item, dict) and item.get('id') == key), None)
    return None


def migrate(config: dict) -> dict:
    """返回配置；含旧推送设置时生成迁移后的副本，格式错误抛出 ConfigError。"""
    if 'push_rule' not in config:
        return config
    result = dict(config)
    try:
        push = _LegacyPushRule.model_validate(result.pop('push_rule'))
    except ValidationError:
        raise ConfigError('push_rule：旧推送规则格式不合法') from None
    if not all((push.source_id, push.repository, push.branch, push.channel_id)):
        if push.enabled:
            raise ConfigError('push_rule：旧推送规则缺少来源、仓库、分支或渠道')
        return result
    # 旧版允许停用的表单保留已移除的绑定；这种草稿不能转换成已配置的路由。
    source_type = _bound_type(config, 'sources', push.source_id)
    channel_type = _bound_type(config, 'channels', push.channel_id)
    if push.enabled and (source_type, channel_type) != ('gitea', 'webhook'):
        raise ConfigError('push_rule：旧推送规则需要绑定 Gitea 事件源和出站 Webhook')
    if source_type is None or channel_type is None:
        return result

    rules = result.get('rules', [])
    if not isinstance(rules, list):
        raise ConfigError('rules：必须填写规则列表')
    # 同一个标识关联历史任务、通知控制和追踪记录；迁移后不再保留其特殊地位。
    rule = {
        'id': 'push_rule', 'enabled': push.enabled, 'source_id': push.source_id, 'event_type': 'gitea.push',
        'conditions': {'all': [{'field': field, 'op': 'eq', 'value': getattr(push, field)}
                               for field in ('repository', 'branch')]},
        'channel_ids': [push.channel_id], 'template_id': push.template_id or '', 'stop': False,
    }
    result['rules'] = [rule, *rules]
    return result
