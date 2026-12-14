"""通用出站 Webhook：按任务快照发送一次标准 JSON，不跟随重定向。"""

import json
from contextlib import closing
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from urllib.parse import SplitResult, urlsplit

from .delivery_result import SendResult


_TIMEOUT_SECONDS = 5  # 防止离线接收端持续占用发送线程


def parse_address(address: str) -> SplitResult:
    """解析管理员配置的固定 HTTP(S) 端点，含认证信息、查询参数或无效地址抛出 ValueError。"""
    # URL 会进入普通配置和导出，认证只接受独立令牌，不允许查询串或用户信息夹带秘密。
    if (not address.isascii() or not address.isprintable()
            or any(c in address for c in ' \\?#{}')):
        raise ValueError('无效的 Webhook 地址')
    url = urlsplit(address)
    if (url.scheme not in ('http', 'https') or not url.hostname or url.username is not None
            or url.port == 0 or url.netloc.endswith(':')
            or not all(c.isalnum() or c in '.-_:' for c in url.hostname)):
        raise ValueError('无效的 Webhook 地址')
    return url


def send_once(*, address: str, token: str | None, message: str,
              notification_id: str, delivery_id: str) -> SendResult:
    """向受信地址投递消息及调用方提供的两个标识，可附当前 Bearer 令牌；返回单次结果。"""
    try:
        url = parse_address(address)
    except ValueError:
        return SendResult('permanent', '接收地址无效')
    connection = HTTPSConnection if url.scheme == 'https' else HTTPConnection
    headers = {'Content-Type': 'application/json'}
    if token:
        headers['Authorization'] = f'Bearer {token}'
    payload = {'message': message, 'notification_id': notification_id, 'delivery_id': delivery_id}
    with closing(connection(url.hostname, url.port, timeout=_TIMEOUT_SECONDS)) as client:
        # 一旦开始发送就不能排除对方已经处理，故与建连失败分开归类。
        try:
            client.connect()
        except (OSError, HTTPException, UnicodeError):
            return SendResult('connection_error', '无法连接接收端')
        try:
            client.request('POST', url.path or '/', json.dumps(payload).encode(), headers)
            with client.getresponse() as response:
                # 只保留状态码。响应正文、原因短语甚至重定向目标都可能回显凭据。
                code = response.status
        except ValueError:
            return SendResult('permanent', '请求格式无效')
        except (OSError, HTTPException):
            return SendResult('unknown', '未能确认接收结果')
    if 200 <= code < 300:
        return SendResult('success', '发送成功', code)
    if code >= 500 or code in (408, 425, 429):  # 服务端故障、超时、过早请求或限流
        return SendResult('temporary', '接收端暂时无法处理', code)
    return SendResult('permanent', '接收端拒绝请求或要求重定向', code)
