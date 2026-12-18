"""读取事件源上报请求并调用适配器，将失败转换为不含报文或凭据的响应。"""

from fastapi import HTTPException, Request

from gateway.adapter_sdk import InvalidField, SourceRequest
from gateway.runtime import adapter_settings


async def raw_body(request: Request) -> bytes:
    """读取 request 的原始报文字节；超出接收上限时返回 HTTP 413。"""
    body = bytearray()
    async for chunk in request.stream():
        # 未验签请求也会消耗内存，按实际流量限制单次接入为 10 MiB。
        if len(body) + len(chunk) > 10 * 1024 * 1024:
            raise HTTPException(413, '请求体过大')
        body.extend(chunk)
    return bytes(body)


def parse_adapter(adapter, db, source, headers, body):
    """用 source 当前凭据调用 adapter，返回规范事件和敏感字段；解析或验签失败返回 HTTP 错误。"""
    if not adapter:
        raise HTTPException(503, '来源适配器不可用')
    try:
        settings = adapter_settings.read(db, 'source', source, adapter.manifest)
    except ValueError:
        raise HTTPException(503, '来源适配器设置不完整') from None
    try:
        event = adapter.handler(SourceRequest(dict(headers), body, settings))
    except PermissionError:
        raise HTTPException(401, '验签失败') from None
    except InvalidField as exc:
        raise HTTPException(422, f'{exc.path} 缺失或格式错误') from None
    except ValueError:
        raise HTTPException(422, '来源报文格式或操作错误') from None
    except (Exception, SystemExit):
        # 不把适配器异常正文传给上报方或服务端日志。
        raise HTTPException(503, '来源适配器处理失败') from None
    try:
        return adapter.manifest.event_data(event), adapter.manifest.sensitive_fields
    except ValueError:
        raise HTTPException(503, '来源适配器事件与清单不符') from None
