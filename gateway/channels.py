"""投递渠道实例管理，普通配置与实例凭据在同一写锁下分别保存。"""

import sqlite3
from datetime import UTC, datetime
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from . import adapter_settings, external_channels, smtp, webhook
from .config_schema import ConfigError
from .delivery_result import SendResult
from .store import Store


admin = APIRouter(prefix='/channels')


class _WebhookSettings(BaseModel, extra='forbid'):
    type: Literal['webhook']
    name: str = Field(min_length=1, max_length=64, pattern=r'\S')
    url: str = Field(min_length=1, max_length=2048)
    enabled: bool = Field(strict=True)
    auth: Literal['none', 'bearer']


class _WebhookForm(_WebhookSettings):
    token: str | None = Field(default=None, exclude=True, max_length=4096, pattern=r'^[!-~]+$')


class _WebhookConfig(_WebhookSettings):
    id: str


class _SMTPSettings(BaseModel, extra='forbid'):
    type: Literal['smtp']
    name: str = Field(min_length=1, max_length=64, pattern=r'\S')
    enabled: bool = Field(strict=True)
    host: str = Field(min_length=1, max_length=253, pattern=r'^[a-zA-Z0-9][a-zA-Z0-9.:-]*$')
    port: int = Field(strict=True, ge=1, le=65535)
    encryption: Literal['none', 'starttls', 'tls']
    auth: Literal['none', 'password']
    sender: str = Field(max_length=254)


class _SMTPForm(_SMTPSettings):
    username: str | None = Field(default=None, exclude=True, max_length=256, pattern=r'^[ -~]+$')
    password: str | None = Field(default=None, exclude=True, max_length=4096, pattern=r'^[ -~]+$')


class _SMTPConfig(_SMTPSettings):
    id: str


def _smtp_settings(channel):
    if not smtp.valid_address(channel.sender):
        raise ConfigError('sender：必须填写单个发件邮箱')
    if channel.auth == 'password' and channel.encryption == 'none':
        raise ConfigError('encryption：密码认证必须启用 TLS')


def validate_config(value: dict) -> None:
    """校验普通渠道实例 value；非法字段、地址或认证组合抛出 ValueError。"""
    if value['type'] == 'smtp':
        _smtp_settings(_SMTPConfig.model_validate(value))
        return
    instance = _WebhookConfig.model_validate(value)
    try:
        webhook.parse_address(instance.url)
    except ValueError:
        raise ConfigError('url 必须是无认证信息、查询参数和片段的 HTTP(S) 地址') from None


def initialize(db: sqlite3.Connection, store: Store) -> None:
    """创建 SMTP 凭据表并补充旧版令牌的授权端点；数据库写入错误透传。"""
    db.execute('''CREATE TABLE IF NOT EXISTS auth.smtp_credentials (
        channel_id TEXT PRIMARY KEY, host TEXT NOT NULL, port INTEGER NOT NULL,
        encryption TEXT NOT NULL, username TEXT NOT NULL, password TEXT NOT NULL)''')
    for channel in store.read_config()['channels']:
        if channel['type'] == 'webhook' and channel['auth'] == 'bearer':
            db.execute('UPDATE auth.channel_tokens SET url=? WHERE channel_id=? AND url IS NULL',
                       (channel['url'], channel['id']))


def check_tokens(config: dict, db: sqlite3.Connection) -> None:
    """校验 config 中的令牌与 db 中授权端点一致；不一致抛出 ConfigError，数据库异常透传。"""
    for index, channel in enumerate(config['channels']):
        if channel['type'] == 'webhook' and channel['auth'] == 'bearer':
            row = db.execute('SELECT url FROM auth.channel_tokens WHERE channel_id=?',
                             (channel['id'],)).fetchone()
            if not row or (row['url'] and row['url'] != channel['url']):
                raise ConfigError(f'channels[{index}].url：请在渠道表单为该地址指定令牌')
        if channel['type'] == 'smtp' and channel['auth'] == 'password' and not _smtp_credentials(db, channel):
            raise ConfigError(f'channels[{index}].host：请在渠道表单为该服务器配置 SMTP 凭据')


def _smtp_credentials(db, channel):
    return db.execute('SELECT username, password FROM auth.smtp_credentials '
                      'WHERE channel_id=? AND host=? AND port=? AND encryption=?',
                      (channel['id'], channel['host'], channel['port'], channel['encryption'])).fetchone()


@admin.get('/adapters')
def _catalog(request: Request):
    state = request.app.state
    return {'adapters': [a.manifest for a in state.channel_adapters.values()], 'errors': state.channel_errors}


@admin.get('')
def _list(request: Request):
    store = request.app.state.store
    return store.read_config()['channels']


@admin.post('', status_code=201)
def _create(request: Request, form: _WebhookForm | _SMTPForm | external_channels.Form):
    return _save(request, form, None)


@admin.put('/{channel_id}')
def _update(request: Request, channel_id: str, form: _WebhookForm | _SMTPForm | external_channels.Form):
    return _save(request, form, channel_id)


def _save(request: Request, form: _WebhookForm | _SMTPForm | external_channels.Form, channel_id: str | None):
    if isinstance(form, external_channels.Form):
        return _save_external(request, form, channel_id)
    store: Store = request.app.state.store
    if isinstance(form, _SMTPForm):
        _smtp_settings(form)
    else:
        try:
            webhook.parse_address(form.url)
        except ValueError:
            raise HTTPException(422, '请输入不含凭据、查询参数或片段的 HTTP(S) 地址') from None
    with store.transaction() as db:
        config = store.read_config()
        existing = _find(config, channel_id) if channel_id else None
        if channel_id and (not existing or existing['type'] != form.type):
            raise HTTPException(404, '未找到该渠道实例')
        key = channel_id or uuid4().hex
        if isinstance(form, _SMTPForm):
            _save_smtp_credentials(db, form, key, existing)
        elif form.auth == 'none':
            if form.token:
                raise HTTPException(422, '未启用认证时请勿填写令牌')
            db.execute('DELETE FROM auth.channel_tokens WHERE channel_id=?', (key,))
        elif form.token:
            db.execute('INSERT OR REPLACE INTO auth.channel_tokens VALUES (?, ?, ?)',
                       (key, form.token, form.url))
        elif not existing or existing['auth'] != 'bearer' or existing['url'] != form.url:
            # 地址改变时旧端点的令牌不能被静默带给新端点。
            raise HTTPException(422, '首次启用认证或更换地址时必须填写 Bearer 令牌')
        channel = {'id': key, **form.model_dump()}
        if existing:
            existing.update(channel)
        else:
            config['channels'].append(channel)
        store.audit(db, request.state.actor, 'channel_update' if existing else 'channel_create')
        store.write_config(config)
    return channel


def _save_external(request, form, channel_id):
    adapter = request.app.state.channel_adapters.get(form.type)
    if not adapter:
        raise HTTPException(422, '外置渠道不可用')
    store = request.app.state.store
    with store.transaction() as db:
        config = store.read_config()
        if channel_id:
            channel = _find(config, channel_id)
            if not channel or channel['type'] != form.type:
                raise HTTPException(404, '未找到该外置渠道实例')
        else:
            channel = {'id': uuid4().hex, 'type': form.type}
            config['channels'].append(channel)
        channel.update(name=form.name, enabled=form.enabled)
        try:
            adapter_settings.update(db, 'channel', channel, adapter.manifest, form.settings)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        store.audit(db, request.state.actor, 'channel_update' if channel_id else 'channel_create')
        store.write_config(config)
    return channel


def _save_smtp_credentials(db, form, key, existing):
    if form.auth == 'none':
        if form.username or form.password:
            raise HTTPException(422, '未启用认证时请勿填写 SMTP 凭据')
        db.execute('DELETE FROM auth.smtp_credentials WHERE channel_id=?', (key,))
    elif form.username and form.password:
        db.execute('INSERT OR REPLACE INTO auth.smtp_credentials VALUES (?, ?, ?, ?, ?, ?)',
                   (key, form.host, form.port, form.encryption, form.username, form.password))
    elif (form.username or form.password or not existing or existing['auth'] != 'password'
          or not _smtp_credentials(db, {'id': key, **form.model_dump()})):
        # 不把旧口令静默转交给另一台服务器或复用到不同的加密连接。
        raise HTTPException(422, '首次启用认证或更改连接设置时必须填写 SMTP 用户名与密码')


class _TestTarget(BaseModel, extra='forbid'):
    channel_id: str = Field(min_length=1)
    address: str | None = Field(default=None, max_length=254)


def _find(config: dict, channel_id: str) -> dict | None:
    return next((item for item in config['channels'] if item['id'] == channel_id), None)


def resolve_address(channel: dict) -> str:
    """从已验证的 channel 配置返回应写入任务快照的固定地址；缺少结构时抛 KeyError。"""
    return channel['settings']['address'] if 'settings' in channel else channel['url']


def send_once(store: Store, adapters: external_channels.Registry, *, channel_id: str,
              address: str, message: str, notification_id: str, delivery_id: str, channel_type: str,
              subject: str | None = None) -> SendResult:
    """按任务固定的渠道类型、地址、正文、可选主题和标识发送一次，用实例 ID 读取当前凭据。

    返回供调度器记录的脱敏结果；存储读取异常透传，不在发送期间持锁。
    """
    with store.transaction(write=False) as db:
        channel = _find(store.read_config(), channel_id)
        if not channel or not channel['enabled']:
            return SendResult('permanent', '渠道不存在或未启用')
        if channel['type'] != channel_type:
            return SendResult('permanent', '渠道类型已变更，不能执行原投递任务')
        adapter = token = credentials = None
        if channel_type == 'smtp':
            if channel['auth'] == 'password':
                row = _smtp_credentials(db, channel)
                if not row:
                    return SendResult('permanent', 'SMTP 凭据缺失或未授权此服务器')
                credentials = (row['username'], row['password'])
        elif channel_type != 'webhook':
            adapter = adapters.get(channel['type'])
            if not adapter:
                return SendResult('permanent', '外置渠道不可用')
            if resolve_address(channel) != address:
                return SendResult('permanent', '外置渠道配置不再授权此投递地址')
            try:
                values = adapter_settings.read(db, 'channel', channel, adapter.manifest)
            except ValueError:
                return SendResult('permanent', '外置渠道设置或凭据无效')
        elif channel['auth'] == 'bearer':
            row = db.execute('SELECT token, url FROM auth.channel_tokens WHERE channel_id=?',
                             (channel_id,)).fetchone()
            if not row:
                return SendResult('permanent', '渠道凭据缺失')
            # 排队任务固定旧地址；只允许同一端点轮换凭据，不能把新端点的令牌发给旧端点。
            if row['url'] != address:
                return SendResult('permanent', '渠道凭据未授权此投递地址')
            token = row['token']
    if channel['type'] == 'smtp':
        return smtp.send_once(channel=channel, address=address, body=message, subject=subject or '事件通知',
                              delivery_id=delivery_id, credentials=credentials)
    if adapter:
        return external_channels.send_once(adapter, address=address, message=message,
                                           notification_id=notification_id, delivery_id=delivery_id,
                                           values=values)
    return webhook.send_once(address=address, token=token, message=message,
                             notification_id=notification_id, delivery_id=delivery_id)


def send_test(store: Store, adapters: external_channels.Registry, *, target_channel_id: str, message: str, actor: str, action: str,
              address: str | None = None, subject: str | None = None) -> SendResult:
    """仅向显式测试目标发送 message 和可选 subject，返回脱敏结果并为 actor 审计 action。

    SMTP 必须另行指定 address；Webhook 与外置渠道只能使用实例端点。内网通保留独立入口。目标错误抛出 HTTPException，数据库错误透传。
    """
    channel = _find(store.read_config(), target_channel_id)
    if not channel or not channel['enabled'] or channel['type'] == 'nwt':
        raise HTTPException(422, '请选择已启用的测试目标')
    if channel['type'] == 'smtp':
        if not address or not smtp.valid_address(address):
            raise HTTPException(422, '请填写单个测试收件邮箱')
    else:
        if address is not None:
            raise HTTPException(422, '此渠道测试仅使用配置的端点')
        address = resolve_address(channel)
    result = send_once(store, adapters, channel_type=channel['type'], channel_id=target_channel_id, address=address,
                       message=message, subject=subject, notification_id=uuid4().hex, delivery_id=uuid4().hex)
    with store.transaction() as db:
        # 测试不进入正式事件或投递队列，也不改变正式投递的统计结果。
        db.execute('''INSERT INTO channel_tests(time, channel_id, name, status, detail, http_status)
                      VALUES (?, ?, ?, ?, ?, ?)''',
                   (datetime.now(UTC).isoformat(), target_channel_id, channel['name'],
                    result.status, result.detail, result.http_status))
        store.audit(db, actor, action, result.status == 'success')
    return result


@admin.post('/test')
def _test(request: Request, target: _TestTarget):
    return send_test(request.app.state.store, request.app.state.channel_adapters,
                     target_channel_id=target.channel_id,
                     address=target.address, subject='通知网关测试消息',
                     message='通知网关测试消息', actor=request.state.actor, action='channel_test')


@admin.get('/tests')
def _tests(request: Request):
    with request.app.state.store.transaction(write=False) as db:
        # 后台与最近操作一样只读最近 100 条，不加载全部历史。
        return [dict(row) for row in db.execute('SELECT * FROM channel_tests ORDER BY id DESC LIMIT 100')]
