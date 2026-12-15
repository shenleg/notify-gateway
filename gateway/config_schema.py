"""解析普通 YAML 并按模块组合校验；错误只允许包含结构位置和固定原因。"""

from collections.abc import Callable

import yaml
from pydantic import BaseModel, Field, ValidationError


class ConfigError(ValueError):
    """普通配置不合规；传入可公开的位置和原因，不得包含原始配置或异常文本。"""


class _Loader(yaml.SafeLoader):
    def compose_node(self, parent, index):
        """禁止别名，防止配置片段相互引用导致表单更新其他实例或无限展开。"""
        event = self.peek_event()
        if self.check_event(yaml.AliasEvent) or getattr(event, 'tag', None):
            raise ConfigError(f'第 {event.start_mark.line + 1} 行：配置不支持 YAML 别名或显式标签')
        return super().compose_node(parent, index)

    def construct_mapping(self, node, deep=False):
        """构造 node 的字符串键映射；重复键或非常规键抛出带位置的 ConfigError。"""
        result = {}
        for key, value in node.value:
            line = key.start_mark.line + 1
            if key.tag != 'tag:yaml.org,2002:str':
                raise ConfigError(f'第 {line} 行：配置键必须是字符串')
            if key.value in result:
                raise ConfigError(f'第 {line} 行：配置键重复')
            result[key.value] = self.construct_object(value, deep=deep)
        return result


def parse_yaml(text: str) -> dict:
    """解析 text 并返回根映射；非法 YAML 抛出不包含输入片段的 ConfigError。"""
    try:
        result = yaml.load(text, Loader=_Loader)
    except ConfigError:
        raise
    except (yaml.YAMLError, RecursionError, ValueError, OverflowError) as exc:
        mark = getattr(exc, 'problem_mark', None)
        location = f'第 {mark.line + 1} 行，第 {mark.column + 1} 列：' if mark else ''
        raise ConfigError(location + 'YAML 格式错误') from None
    if not isinstance(result, dict):
        raise ConfigError('根配置必须是键值映射')
    return result


class _Instance(BaseModel, extra='allow'):
    id: str = Field(pattern=r'^[a-zA-Z0-9_-]+$', max_length=128)
    name: str = Field(min_length=1, max_length=64, pattern=r'\S')
    type: str
    enabled: bool = Field(strict=True)


def _check(path, validator, *args):
    try:
        validator(*args)
    except ConfigError as exc:
        raise type(exc)(f'{path}.{exc}') from None
    except ValidationError as exc:
        problem = exc.errors(include_input=False)[0]
        kind = problem['type']
        # 未知键和动态字段可能来自错误粘贴的凭据；只回显固定结构字段。
        for field in problem['loc']:
            if isinstance(field, int):
                path += f'[{field}]'
            elif field in ('id', 'name', 'enabled', 'type', 'auth', 'url'):
                path += f'.{field}'
        reason = {'missing': '缺少必填字段', 'bool_type': '必须填写 true 或 false',
                  'extra_forbidden': '存在未知字段，凭据应在表单中设置'}.get(kind, '字段类型或内容不合法')
        raise ConfigError(f'{path}：{reason}') from None
    except (ValueError, TypeError, KeyError):
        raise ConfigError(f'{path}：配置内容不合法') from None


class Schema:
    """保存当前网关的分区与实例校验函数；按应用隔离，避免扩展影响其他网关。"""

    def __init__(self):
        self.checks: list[Callable] = []
        self.sections: dict[str, Callable] = {}
        self.instances: dict[str, dict[str, Callable]] = {'sources': {}, 'channels': {}}

    def validate(self, config: dict, db, previous: dict | None = None) -> None:
        """校验 config；previous 仅用于核对不可用渠道未被改动。失败抛出 ConfigError。"""
        for key in ('gateway_name', 'sources', 'channels'):
            if key not in config:
                raise ConfigError(f'{key}：缺少必填字段')
        for key, value in config.items():
            if key in self.instances:
                self._instances(key, value, previous.get('channels', []) if previous and key == 'channels' else [])
            elif key in self.sections:
                _check(key, self.sections[key], value)
            else:
                raise ConfigError('根配置存在未注册字段，凭据应在表单中设置')

        for validator in self.checks:
            _check('配置', validator, config, db)

    def _instances(self, key, items, saved):
        if not isinstance(items, list):
            raise ConfigError(f'{key}：必须是实例列表')
        seen = set()
        for index, item in enumerate(items):
            path = f'{key}[{index}]'
            _check(path, _Instance.model_validate, item)
            if item['id'] in seen:
                raise ConfigError(f'{path}.id：实例标识重复')
            seen.add(item['id'])
            validator = self.instances[key].get(item['type'])
            if not validator:
                # 失去实现的渠道只能原样保留，不得趁清单不可用时注入未经校验的配置。
                if item in saved:
                    continue
                raise ConfigError(f'{path}.type：未注册的实例类型')
            _check(path, validator, item)
