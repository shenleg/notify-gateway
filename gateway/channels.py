"""管理出站 Webhook 实例、独立凭据和测试发送记录。"""

import sqlite3
from datetime import UTC, datetime
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from . import webhook
from .config_schema import ConfigError
from .delivery_result import SendResult
from .store import Store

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


def _validate(instance):
    try:
        webhook.parse_address(instance.url)
    except ValueError:
        raise ConfigError('url 必须是无认证信息、查询参数和片段的 HTTP(S) 地址') from None
    if (instance.auth == 'header') != (instance.auth_header is not None):
        raise ConfigError('仅自定义头认证需要配置认证头名称')
    webhook.validate_protocol(instance.protocol or webhook.Protocol(), instance.auth_header)


def validate_config(value: dict) -> None:
    """校验普通 Webhook 实例 value；非法字段、协议或端点抛出 ValueError。"""
    _validate(_WebhookConfig.model_validate(value))


def initialize(db: sqlite3.Connection, config: dict) -> None:
    """首次升级为旧 Bearer 令牌绑定有效 config 中的端点；写入失败透传。"""
    for channel in config['channels']:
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


@admin.get('')
def _list(request: Request):
    return request.app.state.store.read_config()['channels']


@admin.post('', status_code=201)
def _create(request: Request, form: _WebhookForm):
    return _save(request, form, None)


@admin.put('/{channel_id}')
def _update(request: Request, channel_id: str, form: _WebhookForm):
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


def _save(request: Request, form: _WebhookForm, channel_id: str | None):
    store: Store = request.app.state.store
    _validate(form)
    with store.transaction() as db:
        config = store.read_config()
        existing = _find(config, channel_id) if channel_id else None
        if channel_id and (not existing or existing['type'] != form.type):
            raise HTTPException(404, '未找到该 Webhook 实例')
        key = channel_id or uuid4().hex
        _save_credentials(db, key, form)
        channel = {'id': key, **form.model_dump(exclude_none=True)}
        # null 是可比较的 JSON 值，不能被递归排除。
        if form.protocol and form.protocol.success:
            channel['protocol']['success'] = form.protocol.success.model_dump()
        if existing:
            config['channels'][config['channels'].index(existing)] = channel
        else:
            config['channels'].append(channel)
        store.audit(db, request.state.actor, 'channel_update' if existing else 'channel_create')
        store.write_config(config)
    return channel


class _TestTarget(BaseModel, extra='forbid'):
    channel_id: str = Field(min_length=1)


def _find(config: dict, channel_id: str) -> dict | None:
    return next((item for item in config['channels'] if item['id'] == channel_id), None)


def send_once(store: Store, *, channel_id: str, address: str, message: str,
              notification_id: str, delivery_id: str, body: bytes | None = None,
              body_format: str | None = None) -> SendResult:
    """用 store 中当前有效的连接设置和授权凭据向任务地址发送快照；存储异常透传。"""
    with store.transaction(write=False) as db:
        channel = _find(store.read_config(), channel_id)
        if not channel or not channel['enabled'] or channel['type'] != 'webhook':
            return SendResult('permanent', '渠道不存在或未启用')
        protocol = webhook.Protocol.model_validate(channel.get('protocol') or {})
        auth, header, signature = channel['auth'], channel.get('auth_header'), protocol.signature_header
        row = _credential(db, channel_id) if auth != 'none' or signature is not None else None
        if (auth != 'none' and not _auth_matches(row, address, auth, header)
                or signature is not None and not _signature_matches(row, address, signature)):
            # 新端点的新凭据不能被已排队的旧端点取用。
            return SendResult('permanent', '渠道凭据缺失或未授权此投递地址')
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


def send_test(store: Store, *, target_channel_id: str, message: str, actor: str, action: str,
              event: dict | None = None) -> SendResult:
    """将正文和可选已脱敏业务事件发送给显式测试目标，记录单次结果及操作审计。

    actor 和固定 action 用于审计；目标无效抛出 HTTPException，存储异常透传。不创建正式任务。
    """
    channel = _find(store.read_config(), target_channel_id)
    if not channel or not channel['enabled'] or channel['type'] != 'webhook':
        raise HTTPException(422, '请选择已启用的 Webhook 测试目标')
    protocol = webhook.Protocol.model_validate(channel.get('protocol') or {})
    notification, delivery = uuid4().hex, uuid4().hex
    if event is None:
        event = {'source_id': 'test', 'event_id': 'test', 'type': 'gateway.test', 'actor': actor}
    try:
        body = webhook.render_body(protocol, message=message, notification_id=notification,
                                   delivery_id=delivery, event=event)
    except (ValueError, RecursionError):
        body = None
    result = send_once(store, channel_id=target_channel_id, address=channel['url'], message=message,
                       notification_id=notification, delivery_id=delivery, body=body, body_format=protocol.body_format)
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
    return send_test(request.app.state.store, target_channel_id=target.channel_id,
                     message='通知网关测试消息', actor=request.state.actor, action='channel_test')


@admin.get('/tests')
def _tests(request: Request):
    with request.app.state.store.transaction(write=False) as db:
        return [dict(row) for row in db.execute('SELECT * FROM channel_tests ORDER BY id DESC LIMIT 100')]
