"""通用出站 Webhook 的受信协议、正文构造和单次发送，不跟随重定向。"""

import base64
import hmac
import json
import re
from contextlib import closing
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from typing import Literal
from urllib.parse import SplitResult, urlencode, urlsplit

from pydantic import BaseModel, Field

from gateway.policy import conditions, template_text
from gateway.runtime.config_schema import ConfigError
from .delivery_result import SendResult

_RESPONSE_LIMIT = 65536  # 业务判定只需小型 JSON，限制响应占用。
_BODY_LIMIT = 262144  # 限制多个占位符重复同一长字段造成的放大。
_HEADER = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_RESERVED = {'host', 'content-type', 'content-length', 'transfer-encoding', 'connection',
             'te', 'trailer', 'upgrade', 'expect', 'proxy-connection', 'authorization',
             'proxy-authorization', 'cookie', 'x-delivery-id', 'x-notification-id'}
_CONTENT_TYPE = {'json': 'application/json', 'form': 'application/x-www-form-urlencoded',
                 'text': 'text/plain; charset=utf-8'}


class _Success(BaseModel, extra='forbid'):
    field: str = Field(max_length=256, pattern=r'^[\w-]+(?:\.[\w-]+)*$')
    value: str | bool | int | float | None


class Protocol(BaseModel, extra='forbid'):
    """声明普通传输参数和正文模板；结构不合法时抛出 ValidationError。"""

    method: Literal['POST', 'PUT', 'PATCH'] = 'POST'
    body_format: Literal['json', 'form', 'text'] = 'json'
    signature_header: str | None = None
    headers: dict[str, str] = Field(default_factory=dict, max_length=32)
    timeout_seconds: int = Field(default=5, strict=True, ge=1, le=60)
    body_template: str | None = Field(default=None, max_length=65536)
    success: _Success | None = None


def _header_name(name, seen):
    if not _HEADER.fullmatch(name) or len(name) > 128 or name.lower() in seen:
        raise ConfigError('请求头名称重复、保留或格式不合法')
    seen.add(name.lower())


def validate_protocol(protocol: Protocol, auth_header: str | None = None) -> None:
    """校验协议与认证头是否兼容；成功无返回值，不合规时抛出脱敏 ConfigError。"""
    seen = set(_RESERVED)
    for name in (auth_header, protocol.signature_header):
        if name is not None:
            _header_name(name, seen)
    for name, value in protocol.headers.items():
        _header_name(name, seen)
        # 普通头仅接受静态元数据；认证应使用独立凭据。
        compact = name.lower().replace('-', '').replace('_', '')
        if (any(part in compact for part in ('token', 'secret', 'auth', 'apikey', 'signature', 'password', 'credential', 'cookie'))
                or not value.isascii() or not value.isprintable() or len(value) > 4096
                or value.startswith(' ') or '{' in value or '}' in value):
            raise ConfigError('普通请求头不合法；认证请使用独立凭据')
    if protocol.body_template is not None:
        try:
            if protocol.body_format == 'text':
                template_text.parse(protocol.body_template, '出站正文')
            else:
                node = _template_data(protocol)
                _json_template(node, None)
                json.dumps(node, allow_nan=False)
        except (ValueError, RecursionError, OverflowError):
            raise ConfigError('请求体模板不合法') from None


def _template_data(protocol):
    node = json.loads(protocol.body_template)
    if protocol.body_format == 'form' and (not isinstance(node, dict) or
                                          not all(isinstance(value, str) for value in node.values())):
        raise ValueError('表单需要键值对象及字符串值')
    return node


def _json_template(node, scope):
    remaining = _BODY_LIMIT

    def visit(value):
        nonlocal remaining
        if isinstance(value, dict):
            if any('{{' in key or '{%' in key for key in value):
                raise ValueError('字段名必须固定')
            return {key: visit(item) for key, item in value.items()}
        if isinstance(value, list):
            return [visit(item) for item in value]
        if isinstance(value, str):
            if scope is None:
                template_text.parse(value, '出站正文')
            else:
                value = template_text.render(value, scope, '出站正文')
                remaining -= len(value)
                if remaining < 0:
                    raise ValueError('出站正文超过上限')
        return value

    # 先解析结构再填充字符串，外部文本不能注入 JSON 字段或表单键。
    return visit(node)


def parse_address(address: str) -> SplitResult:
    """解析固定 HTTP(S) 端点；含认证信息、查询参数或无效地址抛出 ValueError。"""
    # URL 会被导出，因此不允许在查询串或用户信息夹带凭据。
    if (not address.isascii() or not address.isprintable()
            or any(c in address for c in ' \\?#{}')):
        raise ValueError('无效的 Webhook 地址')
    url = urlsplit(address)
    if (url.scheme not in ('http', 'https') or not url.hostname or url.username is not None
            or url.port == 0 or url.netloc.endswith(':')
            or not all(c.isalnum() or c in '.-_:' for c in url.hostname)):
        raise ValueError('无效的 Webhook 地址')
    return url


def render_body(protocol: Protocol, *, message: str, notification_id: str,
                delivery_id: str, event: dict | None = None) -> bytes:
    """用正文、投递标识和已脱敏的统一业务事件渲染请求体；模板错误抛出 ValueError。"""
    payload = {'message': message, 'notification_id': notification_id, 'delivery_id': delivery_id}
    event = event or {}
    # 显式投影公共字段；原始请求、请求头和外部自定义顶层字段不在模板作用域内。
    common = {key: event.get(key) for key in ('source_id', 'event_id', 'type', 'occurred_at',
                                             'actor', 'repository', 'branch')}
    data = event.get('data', {})
    scope = common | payload | {'event': common | {'data': data}, 'data': data}
    if protocol.body_format == 'text':
        text = (message if protocol.body_template is None else
                template_text.render(protocol.body_template, scope, '出站正文'))
        return text.encode()
    if protocol.body_template is not None:
        payload = _json_template(_template_data(protocol), scope)
    if protocol.body_format == 'form':
        return urlencode(payload).encode()
    return json.dumps(payload, allow_nan=False).encode()


def send_once(*, address: str, token: str | None, message: str,
              notification_id: str, delivery_id: str, protocol: Protocol | None = None,
              auth: str = 'bearer', auth_header: str | None = None, signing_secret: str | None = None,
              body: bytes | None = None, body_format: str | None = None) -> SendResult:
    """向固定地址发送一次，可附已授权认证、签名和快照正文；返回脱敏结果。"""
    try:
        url = parse_address(address)
    except ValueError:
        return SendResult('permanent', '接收地址无效')
    protocol = protocol or Protocol()
    connection = HTTPSConnection if url.scheme == 'https' else HTTPConnection
    headers = {'Content-Type': _CONTENT_TYPE[body_format or protocol.body_format],
               'X-Delivery-ID': delivery_id, 'X-Notification-ID': notification_id}
    headers.update(protocol.headers)
    if token and auth == 'basic':
        headers['Authorization'] = 'Basic ' + base64.b64encode(token.encode()).decode()
    elif token and auth == 'header':
        headers[auth_header] = token
    elif token and auth == 'bearer':
        headers['Authorization'] = f'Bearer {token}'
    try:
        if body is None:
            body = render_body(protocol, message=message, notification_id=notification_id, delivery_id=delivery_id)
    except (ValueError, RecursionError):
        return SendResult('permanent', '出站正文渲染失败')
    if signing_secret is not None:
        headers[protocol.signature_header] = hmac.digest(signing_secret.encode(), body, 'sha256').hex()
    code = None
    with closing(connection(url.hostname, url.port, timeout=protocol.timeout_seconds)) as client:
        # 一旦开始发送就不能排除对方已经处理，故与建连失败分开归类。
        try:
            client.connect()
        except (OSError, HTTPException, UnicodeError):
            return SendResult('connection_error', '无法连接接收端')
        try:
            client.request(protocol.method, url.path or '/', body, headers)
            with client.getresponse() as response:
                code = response.status
                if 200 <= code < 300 and protocol.success is not None:
                    # 不保存远端报文及原因短语：接收端可能回显认证值。
                    raw = response.read(_RESPONSE_LIMIT + 1)
                    try:
                        data = json.loads(raw) if len(raw) <= _RESPONSE_LIMIT else None
                        passed = conditions.matches(data, {'op': 'eq', **protocol.success.model_dump()})
                    except (ValueError, RecursionError):
                        passed = False
                    if not passed:
                        return SendResult('permanent', '接收端业务判定未通过', code)
        except ValueError:
            return SendResult('permanent', '请求格式无效')
        except (OSError, HTTPException):
            return SendResult('unknown', '未能确认接收结果', code)
    if 200 <= code < 300:
        return SendResult('success', '发送成功', code)
    if code >= 500 or code in (408, 425, 429):  # 服务端故障、超时、过早请求或限流
        return SendResult('temporary', '接收端暂时无法处理', code)
    return SendResult('permanent', '接收端拒绝请求或要求重定向', code)
