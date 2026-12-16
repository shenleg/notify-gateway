"""通用入站 Webhook：按实例声明生成来源适配器，只提取显式映射的 JSON 字段。"""

import hmac
import json
from datetime import datetime
from math import isfinite
from typing import Annotated, Literal

from pydantic import BaseModel, Field, model_validator

from gateway.adapter_sdk import API_VERSION, Adapter, InvalidField, SourceEvent, SourceManifest, SourceRequest, Text


# 业务输出也采用点路径，限制嵌套深度，避免给持久化与脱敏生成过深的对象。
_Path = Annotated[str, Field(pattern=r'^[\w-]+(\.[\w-]+){0,31}$')]


def _read(payload, path, *, scalar=False, string_array=False):
    value = payload
    for key in path.split('.'):
        if not isinstance(value, dict) or key not in value:
            raise InvalidField(path)
        value = value[key]
    if string_array and isinstance(value, list):
        if not all(isinstance(item, str) and item.strip() for item in value):
            raise InvalidField(path)
        return value
    if scalar and isinstance(value, (bool, int, float)):
        # 非有限值不能写入标准 JSON，也不能通过 string 转换悄悄变成合法业务字段。
        if isinstance(value, float) and not isfinite(value):
            raise InvalidField(path)
        return value
    if not isinstance(value, str) or not value.strip():
        raise InvalidField(path)
    return value


class _FromPath(BaseModel, extra='forbid'):
    path: _Path
    transform: Literal['trim', 'lower', 'upper', 'string'] | None = None

    def extract(self, payload):
        # 只在业务字段原样映射时允许数组，避免把数组误当成单个账号或公共字段。
        value = _read(payload, self.path, scalar=self.transform in (None, 'string'),
                      string_array=self.transform is None)
        if self.transform == 'string':
            return str(value)
        if self.transform:
            return {'upper': str.upper, 'lower': str.lower, 'trim': str.strip}[self.transform](value)
        return value


class _Constant(BaseModel, extra='forbid', strict=True, allow_inf_nan=False):
    constant: Text | int | float | bool

    def extract(self, payload):
        return self.constant


class Mapping(BaseModel, extra='forbid'):
    """声明公共字段路径、类型对照表与业务字段；路径或转换非法时抛出 ValidationError。"""

    event_id: _Path
    actor: _Path
    occurred_at: _Path
    type_path: _Path
    types: dict[Text, Text] = Field(min_length=1)
    fields: dict[_Path, _FromPath | _Constant]

    @model_validator(mode='after')
    def _check_paths(self):
        # a 和 a.b 不能同时作为输出，否则取决于写入顺序，可能覆盖或破坏嵌套对象。
        for path in self.fields:
            parent = path.rpartition('.')[0]
            while parent:
                if parent in self.fields:
                    raise ValueError('业务字段路径冲突')
                parent = parent.rpartition('.')[0]
        return self

    def parse(self, request: SourceRequest) -> SourceEvent:
        """认证 request 并返回映射后的事件；凭据错误抛 PermissionError，报文错误抛 ValueError。"""
        secret = request.settings['secret'].encode()
        if request.settings['auth'] == 'bearer':
            scheme, _, token = request.headers.get('authorization', '').partition(' ')
            if scheme.lower() != 'bearer' or not hmac.compare_digest(token.lstrip(' ').encode(), secret):
                raise PermissionError
        else:
            signature = request.headers.get('x-webhook-signature', '').encode()
            expected = hmac.digest(secret, request.body, 'sha256').hex().encode()
            if not hmac.compare_digest(signature, expected):
                raise PermissionError
        try:
            payload = json.loads(request.body)
        except RecursionError:
            raise ValueError('JSON 嵌套过深') from None
        kind = self.types.get(_read(payload, self.type_path))
        if not kind:
            raise InvalidField(self.type_path)
        data = {}
        for path, field in self.fields.items():
            target = data
            *parents, leaf = path.split('.')
            for key in parents:
                target = target.setdefault(key, {})
            target[leaf] = field.extract(payload)
        identity = _read(payload, self.event_id, scalar=True)
        if type(identity) not in (str, int):
            raise InvalidField(self.event_id)
        occurred_at = _read(payload, self.occurred_at)
        try:
            datetime.fromisoformat(occurred_at)
        except ValueError:
            raise InvalidField(self.occurred_at) from None
        return SourceEvent(event_id=str(identity), type=kind, data=data,
                           actor=_read(payload, self.actor), occurred_at=occurred_at)


def adapter(mapping: dict) -> Adapter[SourceManifest]:
    """按实例 mapping 返回专属清单及解析入口；映射声明不合法时抛出 ValidationError。"""
    spec = Mapping.model_validate(mapping)
    fields = {f'data.{key}': key for key in spec.fields}
    manifest = SourceManifest(id='webhook', name='通用入站 Webhook', version='1.0', api_version=API_VERSION,
                              settings={'auth': {'label': '认证方式'}, 'secret': {'label': '凭据', 'sensitive': True}},
                              events={kind: action for action, kind in spec.types.items()},
                              rule_fields=fields, template_variables=fields, example={})
    return Adapter(manifest, spec.parse)
