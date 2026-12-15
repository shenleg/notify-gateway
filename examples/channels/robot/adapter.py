"""虚构的内网机器人协议：固定端点、独立认证头和显式的业务拒绝响应。"""

import json
from contextlib import closing
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from urllib.parse import urlsplit

from gateway.adapter_sdk import ChannelRequest, SendResult


def send(request: ChannelRequest) -> SendResult:
    """仅发送一次 request，返回协议结果；连接及响应异常转换为结果，设置缺失抛 KeyError。"""
    try:
        url = urlsplit(request.address)
        token = request.settings['token']
        if (url.scheme not in ('http', 'https') or not url.hostname or url.username is not None
                or url.query or url.fragment or not token.isascii() or not token.isprintable()):
            raise ValueError
        transport = HTTPSConnection if url.scheme == 'https' else HTTPConnection
        client = transport(url.hostname, url.port, timeout=5)  # 限制离线目标占用发送线程的时长。
    except ValueError:
        return SendResult('permanent', '机器人配置无效')
    body = {'text': request.message, 'notification_id': request.notification_id,
            'delivery_id': request.delivery_id}
    with closing(client):
        try:
            client.connect()
        except (OSError, HTTPException):
            return SendResult('connection_error', '无法连接机器人')
        try:
            client.request('POST', url.path or '/', json.dumps(body).encode(),
                           {'Content-Type': 'application/json', 'X-Robot-Key': token})
            with client.getresponse() as response:
                code = response.status
                rejected = response.getheader('X-Robot-Result') == 'rejected'
        except (OSError, HTTPException):
            # 已发送的请求可能已被处理，不能直接报告失败。
            return SendResult('unknown', '机器人未确认接收')
    if 200 <= code < 300:
        if rejected:
            return SendResult('permanent', '机器人拒绝消息', code)
        return SendResult('success', '机器人已接收', code)
    if code >= 500 or code == 429:  # 服务端故障或限流允许核心稍后重试。
        return SendResult('temporary', '机器人暂不可用', code)
    return SendResult('permanent', '机器人拒绝消息', code)
