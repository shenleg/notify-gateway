"""管理内网通实例、地址绑定的 Bearer 凭据，以及与正式队列分离的测试。"""

import json
import sqlite3
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from gateway.runtime.config_schema import ConfigError
from . import nwt


admin = APIRouter(prefix='/channels/nwt')


class _Settings(BaseModel, extra='forbid'):
    type: Literal['nwt']
    name: str = Field(min_length=1, max_length=64, pattern=r'\S')
    url: str = Field(min_length=1, max_length=2048)
    enabled: bool = Field(strict=True)
    auth: Literal['bearer']


class _Form(_Settings):
    token: str | None = Field(default=None, exclude=True, max_length=4096, pattern=r'^[!-~]+$')


class _Config(_Settings):
    id: str


class _HealthInput(BaseModel, extra='forbid'):
    pass


class _TestInput(BaseModel, extra='forbid'):
    kind: nwt.TargetKind
    target_id: str = Field(min_length=1, max_length=4096)
    text: str = Field(min_length=1, max_length=4096)


def initialize(db: sqlite3.Connection) -> None:
    """创建与正式投递分离的检查记录表；无返回值，存储异常透传。"""
    # 独立于 Webhook 凭据；YAML 更改渠道类型时不得复用另一协议的令牌。
    db.execute('''CREATE TABLE IF NOT EXISTS auth.nwt_tokens (
        channel_id TEXT PRIMARY KEY, token TEXT NOT NULL, url TEXT NOT NULL)''')
    db.execute('''CREATE TABLE IF NOT EXISTS nwt_checks (
        id INTEGER PRIMARY KEY, time TEXT NOT NULL, channel_id TEXT NOT NULL,
        name TEXT NOT NULL, kind TEXT NOT NULL, result TEXT NOT NULL)''')


def validate_config(value: dict) -> None:
    """校验 YAML 实例配置 value；含独立凭据、异常字段或无效服务地址时抛出 ValueError。"""
    instance = _Config.model_validate(value)
    try:
        nwt.parse_origin(instance.url)
    except ValueError:
        raise ConfigError('url：请输入不含凭据、路径、查询参数或片段的 HTTP(S) 服务根地址') from None


def _find(config, channel_id):
    return next((item for item in config['channels'] if item['id'] == channel_id and item['type'] == 'nwt'), None)


def read_token(db: sqlite3.Connection, channel: dict) -> str | None:
    """在读取有效配置的同一 db 事务中，按实例和授权地址取令牌；未授权返回空，存储异常透传。"""
    if channel['type'] != 'nwt':
        return None
    row = db.execute('SELECT token, url FROM auth.nwt_tokens WHERE channel_id=?', (channel['id'],)).fetchone()
    return row['token'] if row and row['url'] == channel['url'] else None


def check_tokens(config: dict, db) -> None:
    """在配置写入前核对内网通凭据的授权地址；不一致抛出 ConfigError，数据库异常透传。"""
    for index, channel in enumerate(config['channels']):
        if channel['type'] == 'nwt' and not read_token(db, channel):
            raise ConfigError(f'channels[{index}].url：请在内网通表单为该地址指定 Bearer 令牌')


@admin.post('', status_code=201)
def _create(request: Request, form: _Form):
    return _save(request, form)


@admin.put('/{channel_id}')
def _update(request: Request, channel_id: str, form: _Form):
    return _save(request, form, channel_id)


def _save(request, form, channel_id=None):
    store = request.app.state.store
    try:
        nwt.parse_origin(form.url)
    except ValueError:
        raise HTTPException(422, '请输入不含凭据、路径、查询参数或片段的 HTTP(S) 服务根地址') from None
    with store.transaction() as db:
        config = store.read_config()
        existing = _find(config, channel_id) if channel_id else None
        if channel_id and not existing:
            raise HTTPException(404, '未找到该内网通实例')
        key = channel_id or uuid4().hex
        if form.token:
            db.execute('INSERT OR REPLACE INTO auth.nwt_tokens(channel_id, token, url) VALUES (?, ?, ?)',
                       (key, form.token, form.url))
        elif not existing or existing['url'] != form.url:
            raise HTTPException(422, '首次配置或更换地址时必须填写 Bearer 令牌')
        channel = {'id': key, **form.model_dump()}
        if existing:
            existing.update(channel)
        else:
            config['channels'].append(channel)
        action = 'nwt.rotate_token' if existing and form.token else 'nwt.update' if existing else 'nwt.create'
        store.audit(db, request.state.actor, action)
        store.write_config(config)
    return channel


def _resolve(store, channel_id, *, require_enabled=False):
    with store.transaction(write=False) as db:
        channel = _find(store.read_config(), channel_id)
        if not channel:
            raise HTTPException(404, '未找到该内网通实例')
        if require_enabled and not channel['enabled']:
            raise HTTPException(422, '请选择已启用的内网通实例')
        token = read_token(db, channel)
        if not token:
            raise HTTPException(422, '该地址缺少已授权的 Bearer 令牌')
    return channel, token


@admin.post('/{channel_id}/health')
def _health(request: Request, channel_id: str, body: _HealthInput | None = None):
    store = request.app.state.store
    channel, token = _resolve(store, channel_id)
    result = nwt.check_health(address=channel['url'], token=token)
    return _record(store, request.state.actor, channel, 'health', result, result.status == 'ready')


@admin.post('/{channel_id}/test')
def _test(request: Request, channel_id: str, target: _TestInput):
    try:
        nwt.validate_message(target.kind, target.target_id, target.text)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    store = request.app.state.store
    channel, token = _resolve(store, channel_id, require_enabled=True)
    result = nwt.send_once(address=channel['url'], token=token, kind=target.kind,
                           target_id=target.target_id, text=target.text)
    return _record(store, request.state.actor, channel, target.kind, result,
                   result.status == 'transport_acknowledged')


def _record(store, actor, channel, kind, result, ok):
    # 只存固定诊断、协议事实与本地检查 ID；目标、正文和上游响应不进入历史。
    safe = asdict(result)
    with store.transaction() as db:
        cursor = db.execute('INSERT INTO nwt_checks(time, channel_id, name, kind, result) VALUES (?, ?, ?, ?, ?)',
                            (datetime.now(UTC).isoformat(), channel['id'], channel['name'], kind, json.dumps(safe)))
        store.audit(db, actor, 'nwt.health' if kind == 'health' else 'nwt.test_send', ok)
    return {'id': cursor.lastrowid, **safe}


@admin.get('/checks')
def _checks(request: Request):
    with request.app.state.store.transaction(write=False) as db:
        return [dict(row) | {'result': json.loads(row['result'])} for row in db.execute(
            'SELECT * FROM nwt_checks ORDER BY id DESC LIMIT 100')]
