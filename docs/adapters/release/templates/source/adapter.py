"""外置来源模板；未实现协议前拒绝所有上报。"""

from gateway.adapter_sdk import SourceEvent, SourceRequest


def parse(request: SourceRequest) -> SourceEvent:
    """验证 request 的原始报文并返回事件；尚无协议实现，抛出 PermissionError。"""
    raise PermissionError
