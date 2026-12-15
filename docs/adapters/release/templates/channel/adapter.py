"""外置渠道模板；未实现协议前不建立网络连接。"""

from gateway.adapter_sdk import ChannelRequest, SendResult


def send(request: ChannelRequest) -> SendResult:
    """对 request 执行一次发送；模板未接入，直接返回永久失败，不执行 I/O。"""
    return SendResult('permanent', '渠道协议尚未实现')
