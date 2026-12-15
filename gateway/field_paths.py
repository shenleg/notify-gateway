"""为规则、受限模板和离线契约共享 JSON 点路径语义。"""

import re

NAME = r'[a-zA-Z][a-zA-Z0-9_]*'
# 数字段允许在模板索引列表，也可以读取字典的数字键；六位上限沿用模板语言约束。
TEMPLATE_PATH = rf'{NAME}(?:\.(?:{NAME}|[0-9]{{1,6}}))*'
MISSING = object()


def valid_rule_path(path: object) -> bool:
    """判断 path 是否为规则可用的非空点路径；非法输入返回 False。"""
    return isinstance(path, str) and all(part.strip() for part in path.split('.'))


def valid_template_path(path: str) -> bool:
    """判断 path 是否为模板支持的纯字段路径，不含过滤器等语法；非法路径返回 False。"""
    return re.fullmatch(TEMPLATE_PATH, path) is not None


def lookup_path(value: object, path: str, *, default: object = MISSING) -> object:
    """沿 path 从 JSON value 取值，区分显式 null 与不存在的字段；找不到时返回 default。"""
    for part in path.split('.'):
        if isinstance(value, dict) and part in value:
            value = value[part]
        elif isinstance(value, list) and part.isascii() and part.isdecimal():
            # 先限制有效位数再转整数，任意长度的数字路径不能拖垮请求或处理器。
            digits = part.lstrip('0') or '0'
            if len(digits) > len(str(len(value))) or (index := int(digits)) >= len(value):
                return default
            value = value[index]
        else:
            return default
    return value
