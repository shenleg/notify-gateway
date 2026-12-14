"""管理事件源实例：普通设置写 YAML，验签凭据仅写独立凭据库。"""

import sqlite3
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from . import events, gitea
from .config_schema import ConfigError

hooks = APIRouter()
_PARSERS = {'gitea': gitea.parse}
admin = APIRouter(prefix='/sources')


class _SourceConfig(BaseModel, extra='forbid'):
    id: str
    type: Literal['gitea']
    name: str = Field(min_length=1, max_length=64, pattern=r'\S')
    enabled: bool = Field(strict=True)


def validate_config(value: dict) -> None:
    """校验 Gitea 实例公开字段 value；成功无返回值，非法值或密钥字段抛出 ValidationError。"""
    _SourceConfig.model_validate(value)


def check_secrets(config: dict, db: sqlite3.Connection) -> None:
    """检查 config 中已启用的 Gitea 实例在 db 有验签凭据；缺失抛出 ConfigError，查询失败透传。"""
    for index, source in enumerate(config['sources']):
        if source['type'] == 'gitea' and source['enabled']:
            if not db.execute('SELECT 1 FROM auth.source_secrets WHERE source_id=?', (source['id'],)).fetchone():
                raise ConfigError(f'sources[{index}].id：请在事件源表单为该实例设置密钥')


class _NewSource(BaseModel, extra='forbid'):
    type: Literal['gitea']
    name: str = Field(min_length=1, max_length=64, pattern=r'\S')
    secret: str = Field(min_length=1, max_length=512, pattern=r'\S')
    enabled: bool = Field(default=True, strict=True)


class _Changes(BaseModel, extra='forbid'):
    enabled: bool | None = Field(default=None, strict=True)
    secret: str | None = Field(default=None, min_length=1, max_length=512, pattern=r'\S')


def initialize(db: sqlite3.Connection) -> None:
    """在启动事务 db 中准备事件源凭据表；无返回值，数据库错误透传。"""
    db.execute('''CREATE TABLE IF NOT EXISTS auth.source_secrets (
        source_id TEXT PRIMARY KEY, secret TEXT NOT NULL)''')


def _find(config, source_id):
    for source in config['sources']:
        if source['id'] == source_id:
            return source
    raise HTTPException(404, '未配置此事件源')


@admin.get('')
def _list(request: Request):
    sources = request.app.state.store.read_config()['sources']
    return [{key: source[key] for key in ('id', 'name', 'type', 'enabled')} for source in sources]


@admin.post('', status_code=201)
def _create(request: Request, value: _NewSource):
    store = request.app.state.store
    source = {'id': uuid4().hex, 'type': value.type, 'name': value.name.strip(), 'enabled': value.enabled}
    with store.transaction() as db:
        config = store.read_config()
        config['sources'].append(source)
        db.execute('INSERT INTO auth.source_secrets VALUES (?, ?)', (source['id'], value.secret))
        store.audit(db, request.state.actor, 'source.create')
        store.write_config(config)
    return source


@admin.patch('/{source_id}')
def _change(request: Request, source_id: str, value: _Changes):
    if value.enabled is None and value.secret is None:
        raise HTTPException(422, '请选择启停状态或填写新密钥')
    store = request.app.state.store
    with store.transaction() as db:
        config = store.read_config()
        source = _find(config, source_id)
        if value.secret is not None:
            db.execute('INSERT OR REPLACE INTO auth.source_secrets VALUES (?, ?)', (source_id, value.secret))
            store.audit(db, request.state.actor, 'source.rotate')
        if value.enabled is not None:
            source['enabled'] = value.enabled
            store.audit(db, request.state.actor, 'source.enable' if value.enabled else 'source.disable')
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


@hooks.post('/{source_id}', status_code=202)
def _receive(source_id: str, request: Request, tasks: BackgroundTasks, body: bytes = Depends(_raw)):
    store = request.app.state.store
    with store.transaction() as db:
        source = _find(store.read_config(), source_id)
        if source['enabled'] is not True:
            raise HTTPException(403, '事件源已停用')
        row = db.execute('SELECT secret FROM auth.source_secrets WHERE source_id=?', (source_id,)).fetchone()
        if not row:
            raise HTTPException(503, '事件源凭据不可用')
        event = _PARSERS[source['type']](request.headers, body, row['secret'])
        receipt = events.accept(db, source_id, event, request.app.state.sensitive_fields)
    tasks.add_task(events.process_pending, store)
    return receipt
