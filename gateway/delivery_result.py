"""渠道 Adapter 与调度器共用的单次尝试结果，不携带请求或原始响应。"""

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class SendResult:
    """保存一次发送的结果分类、安全说明和可选 HTTP 状态码；构造不执行 I/O。"""

    status: Literal['success', 'connection_error', 'temporary', 'unknown', 'permanent']
    detail: str
    http_status: int | None = None
