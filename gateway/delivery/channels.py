"""管理内置与外置渠道实例、独立凭据和测试发送记录。"""

import sqlite3
from datetime import UTC, datetime
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from gateway.runtime import adapter_settings
from gateway.runtime.config_schema import ConfigError
from gateway.runtime.store import Store
from . import external_channels, nwt, nwt_admin, smtp, webhook
from .delivery_result import SendResult

admin = APIRouter(prefix='/channels')


class _WebhookSettings(BaseModel, extra='forbid'):
    type: Literal['webhook']
    name: str = Field(min_length=1, max_length=64, pattern=r'\S')
    url: str = Field(min_length=1, max_length=2048)
    enabled: bool = Field(strict=True)
    auth: Literal['none', 'bearer', 'basic', 'header']
    auth_header: str | None = None
    protocol: webhook.Protocol | None = None


class _WebhookForm(_WebhookSettings):
    token: str | None = Field(default=None, exclude=True, max_length=4096, pattern=r'^[!-~]+$')
    username: str | None = Field(default=None, exclude=True, max_length=256, pattern=r'^[!-9;-~]+$')
    password: str | None = Field(default=None, exclude=True, max_length=4096, pattern=r'^[ -~]+$')
    signing_secret: str | None = Field(default=None, exclude=True, max_length=4096, pattern=r'^[ -~]+$')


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


def _validate_webhook(instance):
    try:
        webhook.parse_address(instance.url)
    except ValueError:
        raise ConfigError('url 必须是无认证信息、查询参数和片段的 HTTP(S) 地址') from None
    if (instance.auth == 'header') != (instance.auth_header is not None):
        raise ConfigError('仅自定义头认证需要配置认证头名称')
    webhook.validate_protocol(instance.protocol or webhook.Protocol(), instance.auth_header)


def validate_config(value: dict) -> None:
    """校验内置 Webhook 或 SMTP 实例 value；非法配置抛出 ValueError。"""
    if value['type'] == 'smtp':
        _smtp_settings(_SMTPConfig.model_validate(value))
    else:
        _validate_webhook(_WebhookConfig.model_validate(value))


def initialize(db: sqlite3.Connection, store: Store) -> None:
    """创建 SMTP 凭据表并补充旧版令牌的授权端点；数据库写入错误透传。"""
    db.execute('''CREATE TABLE IF NOT EXISTS auth.smtp_credentials (
        channel_id TEXT PRIMARY KEY, host TEXT NOT NULL, port INTEGER NOT NULL,
        encryption TEXT NOT NULL, username TEXT NOT NULL, password TEXT NOT NULL)''')
    for channel in store.read_config()['channels']:
        if channel['type'] == 'webhook' and channel['auth'] == 'bearer':
            db.execute('UPDATE auth.channel_tokens SET url=? WHERE channel_id=? AND url IS NULL AND auth_mode=?',
                       (channel['url'], channel['id'], 'bearer'))


def _credential(db, channel_id):
    return db.execute('SELECT * FROM auth.channel_tokens WHERE channel_id=?', (channel_id,)).fetchone()


def _auth_matches(row, url, mode, header):
    return (row is not None and row['url'] == url and row['auth_mode'] == mode
            and row['auth_header'] == header and bool(row['token']))


def _signature_matches(row, url, header):
    return (row is not None and row['url'] == url and row['signature_header'] == header
            and bool(row['signing_secret']))


def check_tokens(config: dict, db: sqlite3.Connection) -> None:
    """校验有效 config 的凭据与端点及头名称绑定；不一致抛出 ConfigError，数据库异常透传。"""
    for index, channel in enumerate(config['channels']):
        if channel['type'] == 'smtp' and channel['auth'] == 'password' and not _smtp_credentials(db, channel):
            raise ConfigError(f'channels[{index}].host：请在渠道表单为该服务器配置 SMTP 凭据')
        if channel['type'] != 'webhook':
            continue
        auth, url = channel['auth'], channel['url']
        signature = (channel.get('protocol') or {}).get('signature_header')
        if auth == 'none' and signature is None:
            continue
        row = _credential(db, channel['id'])
        if row and row['url'] is not None and row['url'] != url:
            raise ConfigError(f'channels[{index}].url：请在渠道表单为此接收地址填写凭据')
        legacy = row and row['url'] is None and row['auth_mode'] == auth == 'bearer' and row['token']
        if ((auth != 'none' and not (legacy or _auth_matches(row, url, auth, channel.get('auth_header'))))
                or (signature is not None and not _signature_matches(row, url, signature))):
            raise ConfigError(f'channels[{index}]：请在渠道表单为此接收地址和认证配置填写凭据')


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
    return request.app.state.store.read_config()['channels']


@admin.post('', status_code=201)
def _create(request: Request, form: _WebhookForm | _SMTPForm | external_channels.Form):
    return _save(request, form, None)


@admin.put('/{channel_id}')
def _update(request: Request, channel_id: str, form: _WebhookForm | _SMTPForm | external_channels.Form):
    return _save(request, form, channel_id)


def _save_credentials(db, key, form):
    row = _credential(db, key)
    signature = form.protocol.signature_header if form.protocol else None
    token = form.token
    signing_secret = form.signing_secret
    if form.auth == 'basic':
        if token or (form.username is None) != (form.password is None):
            raise HTTPException(422, 'Basic 认证须同时填写用户名和密码')
        if form.username is not None:
            token = f'{form.username}:{form.password}'
    elif form.username is not None or form.password is not None or (form.auth == 'none' and token):
        raise HTTPException(422, '凭据与所选认证方式不匹配')
    if form.auth != 'none' and not token:
        if not _auth_matches(row, form.url, form.auth, form.auth_header):
            raise HTTPException(422, '首次启用或更换认证方式、请求头或接收地址时须填写凭据')
        token = row['token']
    if signature is None and signing_secret is not None:
        raise HTTPException(422, '启用签名后才能填写签名密钥')
    if signature is not None and not signing_secret:
        if not _signature_matches(row, form.url, signature):
            raise HTTPException(422, '首次启用或更换签名头、接收地址时须填写签名密钥')
        signing_secret = row['signing_secret']
    if form.auth == 'none' and signature is None:
        db.execute('DELETE FROM auth.channel_tokens WHERE channel_id=?', (key,))
    else:
        db.execute('''INSERT OR REPLACE INTO auth.channel_tokens
                      (channel_id, token, url, auth_mode, auth_header, signing_secret, signature_header)
                      VALUES (?, ?, ?, ?, ?, ?, ?)''',
                   (key, token or '', form.url, form.auth, form.auth_header, signing_secret, signature))


def _save(request: Request, form: _WebhookForm | _SMTPForm | external_channels.Form, channel_id: str | None):
    if isinstance(form, external_channels.Form):
        return _save_external(request, form, channel_id)
    store: Store = request.app.state.store
    if isinstance(form, _SMTPForm):
        _smtp_settings(form)
    else:
        _validate_webhook(form)
    with store.transaction() as db:
        config = store.read_config()
        existing = _find(config, channel_id) if channel_id else None
        if channel_id and (not existing or existing['type'] != form.type):
            raise HTTPException(404, '未找到该渠道实例')
        key = channel_id or uuid4().hex
        if isinstance(form, _SMTPForm):
            _save_smtp_credentials(db, form, key, existing)
        else:
            _save_credentials(db, key, form)
        channel = {'id': key, **form.model_dump(exclude_none=True)}
        # null 是可比较的 JSON 值，不能被递归排除。
        if isinstance(form, _WebhookForm) and form.protocol and form.protocol.success:
            channel['protocol']['success'] = form.protocol.success.model_dump()
        if existing:
            config['channels'][config['channels'].index(existing)] = channel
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
              subject: str | None = None, body: bytes | None = None,
              body_format: str | None = None, target_kind: nwt.TargetKind | None = None,
              target_id: str | None = None) -> SendResult | nwt.SendResult:
    """按任务固定的渠道类型、地址、正文、可选主题、协议正文或原始内网通目标快照及标识发送一次，用实例 ID 读取当前凭据。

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
        elif channel_type == 'nwt':
            token = nwt_admin.read_token(db, channel) if channel['url'] == address else None
            if not token:
                return SendResult('permanent', '内网通凭据缺失或未授权原投递地址')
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
        else:
            protocol = webhook.Protocol.model_validate(channel.get('protocol') or {})
            auth, header, signature = channel['auth'], channel.get('auth_header'), protocol.signature_header
            row = _credential(db, channel_id) if auth != 'none' or signature is not None else None
            if (auth != 'none' and not _auth_matches(row, address, auth, header)
                    or signature is not None and not _signature_matches(row, address, signature)):
                # 新端点的新凭据不能被已排队的旧端点取用。
                return SendResult('permanent', '渠道凭据缺失或未授权此投递地址')
    if channel_type == 'nwt':
        if target_kind is None or target_id is None:
            return SendResult('permanent', '缺少内网通原始目标')
        try:
            return nwt.send_once(address=address, token=token, kind=target_kind, target_id=target_id, text=message)
        except ValueError as exc:
            return SendResult('permanent', str(exc))
    if channel['type'] == 'smtp':
        return smtp.send_once(channel=channel, address=address, body=message, subject=subject or '事件通知',
                              delivery_id=delivery_id, credentials=credentials)
    if adapter:
        return external_channels.send_once(adapter, address=address, message=message,
                                           notification_id=notification_id, delivery_id=delivery_id,
                                           values=values)
    if body_format is not None and body is None:
        return SendResult('permanent', '出站正文渲染失败')
    if body_format is None and body is None:
        # 只有历史任务没有快照，继续沿用原有标准 JSON；测试调用在进入此处前渲染正文。
        body_format = 'json'
        body = webhook.render_body(webhook.Protocol(), message=message,
                                   notification_id=notification_id, delivery_id=delivery_id)
    return webhook.send_once(address=address, token=row['token'] if auth != 'none' else None,
                             message=message, notification_id=notification_id, delivery_id=delivery_id,
                             protocol=protocol, auth=auth, auth_header=header,
                             signing_secret=row['signing_secret'] if signature is not None else None,
                             body=body, body_format=body_format)


def send_test(store: Store, adapters: external_channels.Registry, *, target_channel_id: str, message: str, actor: str, action: str,
              address: str | None = None, subject: str | None = None, event: dict | None = None) -> SendResult:
    """向显式测试目标发送 message 和可选 subject；Webhook 可引用已脱敏的 event。

    返回脱敏结果并为 actor 审计 action。SMTP 须另行指定 address；Webhook 与外置渠道只使用实例端点。
    内网通保留独立入口；目标无效抛出 HTTPException，数据库错误透传。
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
    notification, delivery = uuid4().hex, uuid4().hex
    body = body_format = None
    if channel['type'] == 'webhook':
        protocol = webhook.Protocol.model_validate(channel.get('protocol') or {})
        body_format = protocol.body_format
        if event is None:
            event = {'source_id': 'test', 'event_id': 'test', 'type': 'gateway.test', 'actor': actor}
        try:
            body = webhook.render_body(protocol, message=message, notification_id=notification,
                                       delivery_id=delivery, event=event)
        except (ValueError, RecursionError):
            pass
    result = send_once(store, adapters, channel_type=channel['type'], channel_id=target_channel_id, address=address,
                       message=message, subject=subject, notification_id=notification, delivery_id=delivery,
                       body=body, body_format=body_format)
    with store.transaction() as db:
        # 测试不进入正式事件或投递队列，也不改变正式统计。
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
        return [dict(row) for row in db.execute('SELECT * FROM channel_tests ORDER BY id DESC LIMIT 100')]
