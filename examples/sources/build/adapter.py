"""虚构的构建失败来源：X-Build-Signature 传原始正文的 HMAC-SHA256 小写十六进制值。"""

import hmac
import json
from datetime import datetime

from gateway.adapter_sdk import InvalidField, SourceEvent, SourceRequest


def _text(data, key, prefix=''):
    value = data.get(key) if isinstance(data, dict) else None
    if not isinstance(value, str) or not value.strip():
        raise InvalidField(prefix + key)
    return value


def parse(request: SourceRequest) -> SourceEvent:
    """验签并从 request 提取构建失败事件；签名不符抛 PermissionError，字段错误抛 ValueError。"""
    expected = hmac.digest(request.settings['signing'].encode(), request.body, 'sha256').hex()
    signature = request.headers.get('x-build-signature', '')
    if not signature.isascii() or not hmac.compare_digest(signature, expected):
        raise PermissionError
    data = json.loads(request.body)
    if _text(data, 'action') != 'failed':
        raise InvalidField('action')
    occurred = _text(data, 'occurred_at')
    try:
        timestamp = datetime.fromisoformat(occurred)
    except ValueError:
        raise InvalidField('occurred_at') from None
    if timestamp.tzinfo is None:
        raise InvalidField('occurred_at')
    build = {key: _text(data.get('build'), key, 'build.') for key in ('id', 'name', 'owner')}
    # 每次重投会更换 request_id，而同一 build.id 可以发生多次变化。
    return SourceEvent(event_id=_text(data, 'change_id'), type='build.failed', occurred_at=occurred,
                       actor=_text(data, 'operator'), data={'site': request.settings['site'], 'build': build})
