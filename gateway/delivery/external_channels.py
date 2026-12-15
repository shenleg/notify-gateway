"""连接受信的外置渠道与网关的实例配置、凭据和单次投递边界。"""

import sqlite3
from types import MappingProxyType
from typing import get_args

from pydantic import BaseModel, Field

from gateway.adapter_sdk import Adapter, ChannelManifest, ChannelRequest, SendResult, SendStatus
from gateway.runtime import adapter_settings
from gateway.runtime.config_schema import ConfigError
from . import webhook


type Registry = dict[str, Adapter[ChannelManifest]]


class Form(BaseModel, extra='forbid'):
    """接收渠道名称、类型、启用状态与动态设置；字段格式错误抛出 ValidationError。"""

    type: str
    name: str = Field(min_length=1, max_length=64, pattern=r'\S')
    enabled: bool = Field(default=False, strict=True)
    settings: dict[str, str]


class Config(Form):
    """普通渠道配置必须包含实例标识；非法字段抛出 ValidationError。"""

    id: str
    enabled: bool = Field(strict=True)


def check(config: dict, db: sqlite3.Connection, adapters: Registry) -> None:
    """按 adapters 与 db 中凭据核验 config 的外置渠道；不合法抛 ConfigError，存储错误透传。"""
    for index, channel in enumerate(config['channels']):
        adapter = adapters.get(channel['type'])
        if not adapter:
            continue
        manifest = adapter.manifest
        path = f'channels[{index}].settings'
        if manifest.public_settings(channel['settings']) != channel['settings']:
            raise ConfigError(f'{path}：仅允许清单声明的普通字段')
        try:
            values = adapter_settings.read(db, 'channel', channel, manifest)
        except ValueError as exc:
            raise ConfigError(f'{path}：{exc}') from None
        # 地址进入配置历史和任务快照，HTTP 端点必须与内置渠道一样剥离认证材料。
        address = values['address']
        if address.strip().lower().startswith(('http:', 'https:')):
            try:
                webhook.parse_address(address)
            except ValueError:
                raise ConfigError(f'{path}.address：请填写无认证信息、查询参数和片段的 HTTP(S) 地址') from None


def send_once(adapter: Adapter[ChannelManifest], *, address: str, message: str,
              notification_id: str, delivery_id: str, values: dict[str, str]) -> SendResult:
    """调用 adapter 一次，返回可落盘的结果；适配器异常或非法结果隔离为本次失败。"""
    settings = {key: value for key, value in values.items() if key != 'address'}
    request = ChannelRequest(address, message, notification_id, delivery_id, MappingProxyType(settings))
    try:
        result = adapter.handler(request)
    except (Exception, SystemExit):
        # 请求可能已到达接收端，不能把入口异常误认为明确拒收。
        return SendResult('unknown', '外置渠道未返回投递结果')
    if (type(result) is not SendResult or type(result.status) is not str
            or result.status not in get_args(SendStatus)
            or type(result.detail) is not str
            or (result.http_status is not None
                and (type(result.http_status) is not int or not 100 <= result.http_status <= 599))):
        return SendResult('unknown', '外置渠道返回格式无效')
    detail = result.detail
    for value in sorted({settings[key] for key in adapter.manifest.sensitive_fields & settings.keys()},
                        key=len, reverse=True):
        detail = detail.replace(value, '***')
    return SendResult(result.status, detail, result.http_status)
