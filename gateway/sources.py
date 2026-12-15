"""管理事件源实例：普通设置写 YAML，验签凭据仅写独立凭据库。"""

import sqlite3
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from . import adapter_settings, events, gitea, inbound, worker
from .adapter_sdk import Adapter, InvalidField, SourceManifest, SourceRequest
from .config_schema import ConfigError

hooks = APIRouter()
_PARSERS = {'gitea': gitea.parse}
BUILTINS = {*_PARSERS, 'webhook'}
admin = APIRouter(prefix='/sources')


class _SourceConfig(BaseModel, extra='forbid'):
    id: str
    type: Literal['gitea']
    name: str = Field(min_length=1, max_length=64, pattern=r'\S')
    enabled: bool = Field(strict=True)


def validate_config(value: dict) -> None:
    """校验 Gitea 实例公开字段 value；成功无返回值，非法值或密钥字段抛出 ValidationError。"""
    _SourceConfig.model_validate(value)


def _adapter(source, adapters):
    # 通用入站的事件类型和字段由实例声明，不共享其他实例的清单。
    if source['type'] == 'webhook':
        return inbound.adapter(source['mapping'])
    return adapters.get(source['type'])


def check_secrets(config: dict, db: sqlite3.Connection, adapters: dict[str, Adapter[SourceManifest]]) -> None:
    """按 adapters 清单和 db 当前凭据核对 config；设置不合法抛出 ConfigError，查询失败透传。"""
    for index, source in enumerate(config['sources']):
        if adapter := _adapter(source, adapters):
            manifest = adapter.manifest
            # 读取凭据会过滤未知项，入库前必须先拒绝它们，避免在历史和导出中保留密钥。
            if manifest.public_settings(source['settings']) != source['settings']:
                raise ConfigError(f'sources[{index}].settings：仅允许清单声明的普通字段')
            try:
                adapter_settings.read(db, 'source', source, manifest)
            except ValueError as exc:
                raise ConfigError(f'sources[{index}].settings：{exc}') from None
        elif source['type'] == 'gitea' and source['enabled']:
            if not db.execute('SELECT 1 FROM auth.source_secrets WHERE source_id=?', (source['id'],)).fetchone():
                raise ConfigError(f'sources[{index}].id：请在事件源表单为该实例设置密钥')


class _NewSource(BaseModel, extra='forbid'):
    type: Literal['gitea']
    name: str = Field(min_length=1, max_length=64, pattern=r'\S')
    secret: str = Field(min_length=1, max_length=512, pattern=r'\S')
    enabled: bool = Field(default=True, strict=True)


class _ExternalSource(BaseModel, extra='forbid'):
    type: str
    name: str = Field(min_length=1, max_length=64, pattern=r'\S')
    settings: dict[str, str]
    enabled: bool = Field(default=False, strict=True)


class ExternalConfig(_ExternalSource):
    """检查来源适配器配置的公共结构；继承表单字段并要求实例标识，非法值抛出 ValidationError。"""

    id: str


class _InboundSource(_ExternalSource):
    type: Literal['webhook']
    mapping: inbound.Mapping


class InboundConfig(_InboundSource):
    """校验普通配置中的入站实例，要求已有实例标识；字段错误抛出 ValidationError。"""

    id: str
    settings: dict[Literal['auth'], Literal['bearer', 'hmac-sha256']]


class _Changes(BaseModel, extra='forbid'):
    mapping: inbound.Mapping | None = None
    settings: dict[str, str] | None = None
    enabled: bool | None = Field(default=None, strict=True)
    secret: str | None = Field(default=None, min_length=1, max_length=512, pattern=r'\S')


def initialize(db: sqlite3.Connection) -> None:
    """在启动事务 db 中准备事件源凭据表；无返回值，数据库错误透传。"""
    adapter_settings.initialize(db)
    db.execute('''CREATE TABLE IF NOT EXISTS auth.source_secrets (
        source_id TEXT PRIMARY KEY, secret TEXT NOT NULL)''')


def _find(config, source_id):
    for source in config['sources']:
        if source['id'] == source_id:
            return source
    raise HTTPException(404, '未配置此事件源')


@admin.get('/adapters')
def _catalog(request: Request):
    state = request.app.state
    return {'adapters': [a.manifest for a in state.source_adapters.values()], 'errors': state.source_errors}


@admin.get('')
def _list(request: Request):
    sources = request.app.state.store.read_config()['sources']
    result = []
    for source in sources:
        item = {key: source[key] for key in ('id', 'name', 'type', 'enabled')}
        adapter = _adapter(source, request.app.state.source_adapters)
        if 'mapping' in source:
            item['mapping'] = source['mapping']
        if adapter:
            item['settings'] = adapter.manifest.public_settings(source.get('settings', {}))
        result.append(item)
    return result


def _save_settings(request, db, source, settings):
    adapter = _adapter(source, request.app.state.source_adapters)
    if not adapter:
        raise HTTPException(422, '来源适配器不可用')
    try:
        adapter_settings.update(db, 'source', source, adapter.manifest, settings)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return adapter.manifest.sensitive_fields


@admin.post('', status_code=201)
def _create(request: Request, value: _NewSource | _InboundSource | _ExternalSource):
    store = request.app.state.store
    source = {'id': uuid4().hex, 'type': value.type, 'name': value.name.strip(), 'enabled': value.enabled}
    with store.transaction() as db:
        config = store.read_config()
        config['sources'].append(source)
        if isinstance(value, _InboundSource):
            source['mapping'] = value.mapping.model_dump(exclude_unset=True)
        elif value.type == 'webhook':
            raise HTTPException(422, '请填写有效的字段映射')
        if isinstance(value, _ExternalSource):
            _save_settings(request, db, source, value.settings)
            if value.enabled:
                store.audit(db, request.state.actor, 'source.enable')
        else:
            db.execute('INSERT INTO auth.source_secrets VALUES (?, ?)', (source['id'], value.secret))
        store.audit(db, request.state.actor, 'source.create')
        store.write_config(config)
    return source


@admin.patch('/{source_id}')
def _change(request: Request, source_id: str, value: _Changes):
    if value.enabled is None and value.secret is None and not value.settings and value.mapping is None:
        raise HTTPException(422, '请选择启停状态或填写新密钥')
    store = request.app.state.store
    with store.transaction() as db:
        config = store.read_config()
        source = _find(config, source_id)
        if value.mapping is not None:
            if source['type'] != 'webhook':
                raise HTTPException(422, '仅通用入站支持字段映射')
            source['mapping'] = value.mapping.model_dump(exclude_unset=True)
        if value.mapping is not None or value.settings is not None or (value.enabled and source['type'] not in _PARSERS):
            settings = value.settings or {}
            sensitive = _save_settings(request, db, source, settings)
            if settings.keys() & sensitive:
                store.audit(db, request.state.actor, 'source.rotate')
            if value.mapping is not None or settings.keys() - sensitive:
                store.audit(db, request.state.actor, 'source.update')
        if value.secret is not None:
            if source['type'] not in _PARSERS:
                raise HTTPException(422, '请使用适配器声明的凭据字段')
            db.execute('INSERT OR REPLACE INTO auth.source_secrets VALUES (?, ?)', (source_id, value.secret))
            store.audit(db, request.state.actor, 'source.rotate')
        if value.enabled is not None:
            source['enabled'] = value.enabled
            store.audit(db, request.state.actor, 'source.enable' if value.enabled else 'source.disable')
        if value.enabled is not None or value.settings or value.mapping is not None:
            store.write_config(config)
    return {'id': source_id, 'enabled': source['enabled']}


async def _raw(request: Request) -> bytes:
    body = bytearray()
    async for chunk in request.stream():
        # 未验签请求也会消耗内存，按实际流量限制单次接入为 10 MiB。
        if len(body) + len(chunk) > 10 * 1024 * 1024:
            raise HTTPException(413, '请求体过大')
        body.extend(chunk)
    return bytes(body)


def _from_adapter(request, db, source, body):
    adapter = _adapter(source, request.app.state.source_adapters)
    if not adapter:
        raise HTTPException(503, '来源适配器不可用')
    try:
        settings = adapter_settings.read(db, 'source', source, adapter.manifest)
    except ValueError:
        raise HTTPException(503, '来源适配器设置不完整') from None
    try:
        event = adapter.handler(SourceRequest(dict(request.headers), body, settings))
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


@hooks.post('/{source_id}', status_code=202)
def _receive(source_id: str, request: Request, tasks: BackgroundTasks, body: bytes = Depends(_raw)):
    store = request.app.state.store
    with store.transaction() as db:
        source = _find(store.read_config(), source_id)
        if source['enabled'] is not True:
            raise HTTPException(403, '事件源已停用')
        sensitive_fields = request.app.state.sensitive_fields
        if source['type'] in _PARSERS:
            row = db.execute('SELECT secret FROM auth.source_secrets WHERE source_id=?', (source_id,)).fetchone()
            if not row:
                raise HTTPException(503, '事件源凭据不可用')
            event = _PARSERS[source['type']](request.headers, body, row['secret'])
        else:
            event, sensitive = _from_adapter(request, db, source, body)
            sensitive_fields = [*sensitive_fields, *sensitive]
        receipt = events.accept(db, source_id, event, sensitive_fields, source_type=source['type'], body=body)
    request.state.trace_id = receipt['trace_id']
    tasks.add_task(worker.process_pending, store, request.app.state.wake)
    return receipt
