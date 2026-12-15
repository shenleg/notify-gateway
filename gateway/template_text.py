"""受限文本模板：只解释白名单指令和 JSON 路径，字段值永远不作为模板再次执行。"""

import re
from dataclasses import dataclass, field
from datetime import datetime


class TemplateError(ValueError):
    """可展示的模板诊断；传入字段位置与固定原因，不携带事件值。"""


# 后台与事件处理器共用渲染器；分别约束递归、空循环、文本转换和结果大小。
_MAX_DEPTH = 16
_MAX_STEPS = 10000
_MAX_LENGTH = 65536
_MAX_WORK = 1000000
_NAME = r'[a-zA-Z][a-zA-Z0-9_]*'
_PATH = rf'{_NAME}(?:\.(?:{_NAME}|[0-9]{{1,6}}))*'
_FILTER = re.compile(r'''\s*\|\s*(?:(upper|lower|trim)|(default|date|join)\((["'])(.*?)\3\))''')


@dataclass
class _Node:
    kind: str
    text: str
    location: str
    alias: str = ''
    filters: list = field(default_factory=list)
    children: list = field(default_factory=list)
    otherwise: list = field(default_factory=list)


def _expression(text, location):
    match = re.match(_PATH, text)
    if not match:
        raise TemplateError(location + '请填写字段路径')
    node = _Node('value', match[0], location)
    offset = match.end()
    while offset < len(text):
        step = _FILTER.match(text, offset)
        if not step:
            raise TemplateError(location + '字段路径或格式化语法错误')
        name, arg = step[1] or step[2], step[4]
        if name == 'date' and not re.fullmatch(r'(?:%[YmdHMSz]|[- /:.年月日时分秒]){1,48}', arg):
            raise TemplateError(location + '日期格式不合法')
        node.filters.append((name, arg))
        offset = step.end()
    return node


def parse(text: str, label: str) -> list:
    """完整检查 label 所指模板 text，返回节点列表；语法不合法时抛出定位到行列的 TemplateError。"""
    root = current = []
    stack = []
    offset = 0
    while token := re.search(r'{{|{%|}}|%}', text[offset:]):
        start = offset + token.start()
        if start > offset:
            current.append(_Node('text', text[offset:start], label))
        line = text.count('\n', 0, start) + 1
        column = start - text.rfind('\n', 0, start)
        location = f'{label} 第 {line} 行，第 {column} 列：'
        closing = {'{{': '}}', '{%': '%}'}.get(token[0])
        if not closing:
            raise TemplateError(location + '多余的结束标记')
        end = text.find(closing, start + 2)
        if end < 0:
            raise TemplateError(location + '缺少 ' + closing)
        instruction = text[start + 2:end].strip()
        offset = end + 2
        if closing == '}}':
            current.append(_expression(instruction, location))
            continue
        if instruction == 'else' and stack and stack[-1][0].kind == 'if' and current is stack[-1][0].children:
            current = stack[-1][0].otherwise
            continue
        if stack and instruction == 'end' + stack[-1][0].kind:
            _, current = stack.pop()
            continue
        if instruction.startswith('if '):
            node = _expression(instruction[3:].strip(), location)
            node.kind = 'if'
        elif loop := re.fullmatch(rf'for\s+({_NAME})\s+in\s+({_PATH})', instruction):
            node = _Node('for', loop[2], location, loop[1])
        else:
            raise TemplateError(location + '条件或循环语法错误')
        if len(stack) >= _MAX_DEPTH:
            raise TemplateError(location + '嵌套超过上限')
        current.append(node)
        stack.append((node, current))
        current = node.children
    if stack:
        node = stack[-1][0]
        raise TemplateError(node.location + '缺少 end' + node.kind)
    if offset < len(text):
        current.append(_Node('text', text[offset:], label))
    return root


def _value(node, scope, charge):
    value = scope
    for name in node.text.split('.'):
        if isinstance(value, dict):
            value = value.get(name)
        elif isinstance(value, list) and name.isdecimal() and int(name) < len(value):
            value = value[int(name)]
        else:
            value = None
            break
    for op, arg in node.filters:
        charge(node, len(value) if isinstance(value, str) else 1)
        if op == 'default':
            if value is None or value == '':
                value = arg
        elif op == 'join':
            if isinstance(value, list) and all(isinstance(item, str) for item in value):
                charge(node, sum(map(len, value)) + len(arg) * len(value))
                value = arg.join(value)
            elif not isinstance(value, str):
                raise TemplateError(node.location + node.text + ' 需要字符串列表')
        elif value is not None:
            if not isinstance(value, str):
                raise TemplateError(node.location + node.text + ' 需要字符串')
            if op == 'date':
                try:
                    value = datetime.fromisoformat(value).strftime(arg)
                except ValueError:
                    raise TemplateError(node.location + node.text + ' 不是有效的 ISO 日期') from None
            else:
                value = {'upper': str.upper, 'lower': str.lower, 'trim': str.strip}[op](value)
    if value is None:
        raise TemplateError(node.location + '缺失字段 ' + node.text)
    return value


def render(text: str, event: dict, label: str) -> str:
    """按事件 event 填充 label 对应的模板 text，返回纯文本，语法或字段错误抛出 TemplateError。"""
    output = []
    steps = work = length = 0

    def charge(node, cost=1):
        nonlocal steps, work
        steps += 1
        work += cost
        if steps > _MAX_STEPS or work > _MAX_WORK:
            raise TemplateError(node.location + '模板计算量超过上限')

    def emit(node, value):
        nonlocal length
        length += len(value)
        if length > _MAX_LENGTH:
            raise TemplateError(node.location + '消息长度超过上限')
        output.append(value)

    def visit(nodes, scope):
        for node in nodes:
            charge(node, len(node.text))
            if node.kind == 'text':
                emit(node, node.text)
                continue
            value = _value(node, scope, charge)
            if node.kind == 'if':
                visit(node.children if value else node.otherwise, scope)
            elif node.kind == 'for':
                if not isinstance(value, list):
                    raise TemplateError(node.location + node.text + ' 需要列表')
                for item in value:
                    charge(node)
                    visit(node.children, scope | {node.alias: item})
            elif isinstance(value, (dict, list)):
                raise TemplateError(node.location + '请指定子字段或遍历列表')
            else:
                emit(node, str(value))

    visit(parse(text, label), event)
    return ''.join(output)
