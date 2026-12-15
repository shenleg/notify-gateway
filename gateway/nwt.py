"""调用内网通公开 nwtweb HTTP API，一次请求，不执行会话操作或重试。"""

import json
import re
from contextlib import closing
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from typing import Literal
from urllib.parse import SplitResult

from .webhook import parse_address


_MAX_RESPONSE = 1024 * 1024  # 防止异常响应无限占用内存；超出时不推断发送结果。
_HEALTH_TIMEOUT = 5  # 只读探测不需要等待原生消息处理。
_SEND_TIMEOUT = 30  # 覆盖上游后台发送和结果落盘；超时不是取消或送达时限。
_PHASES = ('offline', 'starting', 'online', 'stopping', 'failed')
_MAX_TEXT_BYTES = 4096  # 服务端明确按 UTF-8 字节校验，不截断或拆分。
TargetKind = Literal['user', 'group']


@dataclass(frozen=True)
class RecipientResult:
    """按上游原顺序保存一个成员的发送事实，省略身份和自由文本；构造不执行 I/O。"""

    skipped: bool
    submitted: bool
    transport_acknowledged: bool
    has_error: bool


@dataclass(frozen=True)
class SendResult:
    """一次脱敏的发送结果；构造无 I/O，不抛业务异常。

    submitted 表示至少一路入队，submission 描述覆盖范围，未知不代表未提交。
    transport_acknowledged 不是收件证据，delivery 始终为 unknown。
    """

    status: Literal['transport_acknowledged', 'partial', 'rejected', 'temporary', 'connection_error', 'unknown']
    detail: str
    http_status: int | None = None
    submission: Literal['none', 'some', 'all', 'unknown'] = 'unknown'
    submitted: bool | None = None
    transport_acknowledged: bool | None = None
    business_acknowledged: bool | None = None
    receipt_received: bool | None = None
    delivery: Literal['unknown'] = 'unknown'
    request_id: str | None = None
    recipients: tuple[RecipientResult, ...] = ()


def validate_message(kind: TargetKind, target_id: str, text: str) -> None:
    """检查确为 user/group 原始 ID 和合法 UTF-8 正文；非法参数抛出 ValueError，不改写输入。"""
    if kind not in ('user', 'group') or not target_id.strip():
        raise ValueError('必须指定单聊用户或群聊的原始 ID')
    try:
        target_id.encode('utf-8')
        text_bytes = len(text.encode('utf-8'))
    except UnicodeError:
        raise ValueError('目标 ID 或正文含无效的 UTF-8 字符') from None
    if not 1 <= text_bytes <= _MAX_TEXT_BYTES:
        raise ValueError('正文须为 1–4096 UTF-8 字节')


@dataclass(frozen=True)
class HealthResult:
    """保存脱敏的 nwtweb 健康事实；ready 不代表有人在线或消息已送达，构造不执行 I/O。"""

    status: str
    detail: str
    http_status: int | None = None
    phase: str | None = None
    online_contacts: int | None = None
    contacts_count: int | None = None
    groups_count: int | None = None


def parse_origin(address: str) -> SplitResult:
    """解析管理员配置的 nwtweb HTTP(S) 服务根地址；非根路径或非法地址抛出 ValueError。"""
    origin = parse_address(address)
    if origin.path not in ('', '/'):
        raise ValueError('内网通地址必须是 HTTP(S) 服务根地址')
    return origin


def _request(address, token, method, path, *, payload=None, timeout):
    url = parse_origin(address)
    connection = HTTPSConnection if url.scheme == 'https' else HTTPConnection
    headers = {'Authorization': f'Bearer {token}', 'Accept': 'application/json'}
    body = None
    if payload is not None:
        headers['Content-Type'] = 'application/json'
        body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    with closing(connection(url.hostname, url.port, timeout=timeout)) as client:
        try:
            client.connect()
        except (OSError, HTTPException, UnicodeError):
            return None, None, 'connection_error'
        code = None
        try:
            # 不使用代理或重定向，也不在写请求后重连；对端可能已受理。
            client.request(method, path, body, headers)
            with client.getresponse() as response:
                code = response.status
                if 300 <= code < 400:
                    return code, None, None
                size = response.length
                data = response.read(_MAX_RESPONSE + 1)
                if len(data) > _MAX_RESPONSE or (size is not None and size != len(data)):
                    return code, None, 'invalid_response'
        except (OSError, HTTPException):
            return code, None, 'no_response'
    try:
        value = json.loads(data)
    except (ValueError, RecursionError):
        return code, None, 'invalid_response'
    return (code, value, None) if isinstance(value, dict) else (code, None, 'invalid_response')


def check_health(*, address: str, token: str) -> HealthResult:
    """以当前 token 对配置地址发起一次 GET /health，返回脱敏状态；配置无效抛出 ValueError。"""
    code, body, problem = _request(address, token, 'GET', '/health', timeout=_HEALTH_TIMEOUT)
    if code is not None and 300 <= code < 400:
        return HealthResult('rejected', '内网通要求重定向，已阻止', code)
    if code in (401, 403):
        return HealthResult('rejected', '内网通拒绝访问，请检查 Bearer 令牌和服务访问限制', code)
    if problem == 'connection_error':
        return HealthResult('connection_error', '无法连接内网通服务')
    if not problem and code in (200, 503):
        phase = body.get('phase')
        ready = body.get('status') == 'ready' and phase == 'online'
        unavailable = body.get('status') == 'unavailable' and phase in _PHASES and phase != 'online'
        counts = [body.get(key) for key in ('online_contacts', 'contacts_count', 'groups_count')]
        if ((code == 200 and ready or code == 503 and unavailable)
                and all(type(count) is int and count >= 0 for count in counts)):
            if ready:
                return HealthResult('ready', '内网通后台已就绪，不代表消息已送达', code, phase, *counts)
            return HealthResult('unavailable', '内网通后台尚未就绪', code, phase, *counts)
    return HealthResult('unknown', '未取得有效的内网通健康状态', code)


def send_once(*, address: str, token: str, kind: TargetKind, target_id: str, text: str) -> SendResult:
    """向受信服务和原始目标提交一次消息；返回脱敏证据，配置、目标或正文无效抛出 ValueError。"""
    validate_message(kind, target_id, text)
    code, body, problem = _request(address, token, 'POST', f'/send/{kind}', timeout=_SEND_TIMEOUT,
                                   payload={f'{kind}_id': target_id, 'text': text})
    return _interpret_send(kind, token, code, body, problem)


def _recipient(value):
    if not isinstance(value, dict):
        return None
    skipped, submitted, ack, error = (value.get(key) for key in
                                       ('skipped', 'submitted', 'transport_acknowledged', 'error'))
    if (not all(type(flag) is bool for flag in (skipped, submitted, ack)) or not isinstance(error, str)
            or (skipped and submitted) or (ack and not submitted)):
        return None
    return RecipientResult(skipped, submitted, ack, bool(error))


def _interpret_send(kind, token, code, body, problem):
    unknown = '发送结果未知，请先核实收件侧，不要直接重发'
    if problem == 'connection_error':
        return SendResult('connection_error', '无法建立到内网通服务的连接，未提交', submission='none', submitted=False)
    if code is not None and 300 <= code < 400:
        return SendResult('rejected', '内网通要求重定向，已阻止；发送结果未确认', code)
    if code in (400, 401, 403, 404, 409, 415):
        detail = {401: 'Bearer 令牌无效或已撤销', 403: '服务拒绝访问，请检查服务访问限制',
                  404: '未找到指定目标或公开发送接口', 409: '服务报告目标冲突'}.get(code, '服务拒绝请求，请检查发送参数')
        return SendResult('rejected', detail, code, submission='none', submitted=False)
    if problem or not body:
        return SendResult('unknown', unknown, code)

    command = 1004 if kind == 'user' else 3011  # 上游单聊和群聊原生结果的 command。
    submitted, ack, business, receipt = (body.get(key) for key in (
        'submitted', 'transport_acknowledged', 'business_acknowledged', 'receipt_received'))
    error = body.get('error', '')
    native = (type(body.get('command')) is int and body['command'] == command and body.get('delivery') == 'unknown'
              and all(type(flag) is bool for flag in (submitted, ack, business, receipt))
              and isinstance(error, str) and (not ack or submitted)
              and (kind == 'user' or not (business or receipt)))
    if not native:
        if code == 503 and set(body) == {'error'} and isinstance(error, str) and error:
            return SendResult('temporary', '内网通后台或指定目标尚未就绪，未提交', code, submission='none', submitted=False)
        return SendResult('unknown', unknown, code)

    request_id = body.get('request_id')
    # 公开接口的 ID 来自 16 个随机字节；不接受任意上游字符串，也不回显配置的令牌。
    if not (isinstance(request_id, str) and re.fullmatch(r'[0-9a-f]{32}', request_id) and token not in request_id):
        request_id = None
    facts = {'http_status': code, 'request_id': request_id, 'submitted': submitted, 'transport_acknowledged': ack,
             'business_acknowledged': business, 'receipt_received': receipt}
    if kind == 'user':
        submission = 'all' if submitted else 'none'
        if code == 200 and ack and not error:
            return SendResult('transport_acknowledged', '单聊传输已确认，实际送达未验证', submission=submission, **facts)
    else:
        members = body.get('recipients', [])
        if members == [] and not submitted and code in (408, 503):
            return SendResult('temporary', '内网通暂时未受理，未提交', submission='none', **facts)
        recipients = tuple(_recipient(item) for item in members) if isinstance(members, list) else ()
        members_valid = bool(recipients) and all(item is not None for item in recipients)
        if not members_valid:
            # 群顶层 submitted 只承诺至少一路入队，没有完整名单不能判定全员提交。
            facts['transport_acknowledged'] = None if ack else False
            return SendResult('unknown', unknown, submission='unknown' if submitted else 'none', **facts)
        facts['recipients'] = recipients
        any_submitted = any(item.submitted for item in recipients)
        all_submitted = all(item.submitted for item in recipients)
        any_ack = any(item.transport_acknowledged for item in recipients)
        all_ack = all(item.transport_acknowledged and not item.has_error for item in recipients)
        submission = 'all' if all_submitted else 'some' if any_submitted else 'none'
        if submitted != any_submitted or ack != all_ack:
            facts['transport_acknowledged'] = None
            if submitted != any_submitted:
                submission = 'unknown'
            return SendResult('unknown', unknown, submission=submission, **facts)
        if code == 200 and ack and not error:
            return SendResult('transport_acknowledged', '群成员传输均已确认，实际送达未验证', submission=submission, **facts)
        if submission == 'some' or (any_ack and not all_ack):
            return SendResult('partial', '群聊仅部分成员提交或传输确认，请先核实，不要整群重发',
                              submission=submission, **facts)
        if code == 502 and all(item.skipped for item in recipients):
            return SendResult('temporary', '群内没有可用成员路由，未提交', submission='none', **facts)
    if code in (408, 503) and submission == 'none':
        return SendResult('temporary', '内网通暂时未受理，未提交', submission=submission, **facts)
    return SendResult('unknown', unknown, submission=submission, **facts)
