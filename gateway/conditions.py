"""受限路由条件：只允许沿事件路径读取 JSON 值，拒绝脚本和未知运算符。"""

from typing import Annotated

from pydantic import Field, TypeAdapter, ValidationError
from pydantic_core import SchemaError

from .config_schema import ConfigError


def _pattern(value):
    # 事件正文由外部系统提供；使用已有的 Rust 正则引擎，避免回溯阻塞处理队列。
    return TypeAdapter(Annotated[str, Field(pattern=value)])


def _scalar(value):
    return value is None or isinstance(value, (bool, str, int, float))


def _check(node, depth):
    # 防止递归表达式消耗工作线程的调用栈，正常业务只需少量嵌套。
    if depth > 32 or not isinstance(node, dict):
        raise ConfigError('条件必须是对象且嵌套不超过 32 层')
    if node.keys() == {'not'}:
        return _check(node['not'], depth + 1)
    if node.keys() in ({'all'}, {'any'}):
        children = next(iter(node.values()))
        if not isinstance(children, list) or not children:
            raise ConfigError('all 和 any 需要非空条件列表')
        for child in children:
            _check(child, depth + 1)
        return
    if node.keys() != {'field', 'op', 'value'}:
        raise ConfigError('请填写 field、op、value 或逻辑组合')
    field, op, value = node['field'], node['op'], node['value']
    if not isinstance(field, str) or not all(part.strip() for part in field.split('.')):
        raise ConfigError('字段路径不能为空')
    if op == 'regex' and isinstance(value, str):
        try:
            _pattern(value)
        except SchemaError:
            raise ConfigError('正则表达式不合法') from None
    elif op == 'in' and isinstance(value, list) and all(_scalar(item) for item in value):
        return
    elif op in ('eq', 'ne', 'contains') and _scalar(value):
        return
    elif op in ('gt', 'gte', 'lt', 'lte') and type(value) in (int, float, str):
        return
    else:
        raise ConfigError('运算符或比较值不合法')


def validate(conditions: dict | list) -> None:
    """检查 conditions 的每个分支，根列表表示同时满足；成功无返回值，失败抛出 ConfigError。"""
    for node in conditions if isinstance(conditions, list) else [conditions]:
        _check(node, 1)


def _equal(actual, expected):
    # JSON 的布尔值不是数字；Python 的 True == 1 会让启停标记误命中数字条件。
    return isinstance(actual, bool) == isinstance(expected, bool) and actual == expected


def _compare(actual, op, expected):
    if op == 'regex':
        try:
            _pattern(expected).validate_python(actual, strict=True)
            return True
        except ValidationError:
            return False
    if op == 'eq':
        return _equal(actual, expected)
    if op == 'ne':
        return not _equal(actual, expected)
    if op == 'in':
        return any(_equal(actual, item) for item in expected)
    if op == 'contains':
        if isinstance(actual, list):
            return any(_equal(item, expected) for item in actual)
        return isinstance(actual, str) and isinstance(expected, str) and expected in actual
    if not ((type(actual) in (int, float) and type(expected) in (int, float)) or
            (isinstance(actual, str) and isinstance(expected, str))):
        return False
    return {'lt': actual < expected, 'lte': actual <= expected,
            'gt': actual > expected, 'gte': actual >= expected}[op]


def matches(event: dict, conditions: dict | list) -> bool:
    """判断 event 是否满足已校验的 conditions；缺失字段不命中，未经校验的条件可能抛出 KeyError。"""
    if isinstance(conditions, list):
        return all(matches(event, node) for node in conditions)
    if 'all' in conditions:
        return matches(event, conditions['all'])
    if 'any' in conditions:
        return any(matches(event, node) for node in conditions['any'])
    if 'not' in conditions:
        return not matches(event, conditions['not'])
    actual = event
    for part in conditions['field'].split('.'):
        if isinstance(actual, dict) and part in actual:
            actual = actual[part]
        elif isinstance(actual, list) and part.isdecimal() and len(part) <= len(str(len(actual))) and int(part) < len(actual):
            actual = actual[int(part)]
        else:
            return False
    return _compare(actual, conditions['op'], conditions['value'])
