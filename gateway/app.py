"""装配网关的公共入口、受保护的管理接口和事件源接入入口。"""

import json
import os
import sqlite3
from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import (auth, channels, config, deliveries, events, external_channels, logs, notification_controls,
               nwt_admin, overview, people, replay, resend, retention, rules, sources, targets, templates, trace,
               worker)
from .adapter_sdk import ChannelManifest, SourceManifest, discover
from .config_schema import ConfigError
from .store import Store


class _Settings(BaseModel, extra='forbid', str_strip_whitespace=True):
    gateway_name: str = Field(min_length=1, max_length=64)


def create_app() -> FastAPI:
    """创建单机应用；从 GATEWAY_HOME 加载持久化状态，存储异常时启动失败。"""
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=worker.lifespan)
    store = app.state.store = Store(Path(os.getenv('GATEWAY_HOME', 'runtime')))

    # 首次读取配置也要校验已安装的外置实例，发现必须先于初始化事务。
    root = Path(os.getenv('GATEWAY_ADAPTERS', '/adapters'))
    app.state.source_adapters, app.state.source_errors = discover(
        root / 'sources', SourceManifest, 'parse', sources.BUILTINS)
    app.state.channel_adapters, app.state.channel_errors = discover(
        root / 'channels', ChannelManifest, 'send', {'webhook', 'smtp', 'nwt'})
    for kind in app.state.channel_adapters:
        store.register_instance('channels', kind, external_channels.Config.model_validate)
    store.register_config_check(lambda value, db: external_channels.check(value, db, app.state.channel_adapters))
    for kind in app.state.source_adapters:
        store.register_instance('sources', kind, sources.ExternalConfig.model_validate)
    store.register_config('gateway_name', lambda value: _Settings(gateway_name=value))
    store.register_config('templates', templates.validate_config)
    store.register_config('people', people.validate_config)
    store.register_config('group_chats', targets.validate_group_chats)
    store.register_config('push_rule', rules.PushRule.model_validate)
    store.register_config('rules', rules.validate_config)
    store.register_config('retry_policy', deliveries.RetryPolicy.model_validate)
    store.register_config('sensitive_fields', logs.validate_config)
    store.register_config('retention_days', retention.validate_config)
    store.register_instance('sources', 'gitea', sources.validate_config)
    store.register_instance('sources', 'webhook', sources.InboundConfig.model_validate)
    store.register_instance('channels', 'webhook', channels.validate_config)
    store.register_instance('channels', 'nwt', nwt_admin.validate_config)
    store.register_instance('channels', 'smtp', channels.validate_config)
    store.register_config_check(lambda value, db: sources.check_secrets(value, db, app.state.source_adapters))
    store.register_config_check(channels.check_tokens)
    store.register_config_check(nwt_admin.check_tokens)
    store.register_config_check(rules.check_bindings)
    store.register_config_check(people.check_accounts)

    @app.exception_handler(ConfigError)
    async def invalid_config(request, exc):
        return JSONResponse({'detail': str(exc)}, status_code=422)

    @app.exception_handler(RequestValidationError)
    async def invalid_input(request, exc):
        # 默认校验错误会带上原始 input，其中可能含密码和一次性凭据。
        return JSONResponse({'detail': '请检查输入格式和长度'}, status_code=422)

    @app.middleware('http')
    async def browser_protection(request: Request, call_next):
        origin = request.headers.get('origin')
        if (request.url.path.startswith('/api/') and request.method not in ('GET', 'HEAD')
                and origin and origin != str(request.base_url).rstrip('/')):
            return JSONResponse({'detail': '拒绝跨站操作'}, status_code=403)
        response = await call_next(request)
        response.headers['Cache-Control'] = 'no-store'
        response.headers['Content-Security-Policy'] = (
            "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        return response

    web = Path(__file__).resolve().parents[1] / 'web'
    app.mount('/assets', StaticFiles(directory=web / 'dist'), name='assets')

    @app.get('/')
    def index():
        return FileResponse(web / 'index.html')

    @app.get('/health/live')
    def live():
        return {'alive': True}

    @app.get('/health/ready')
    def ready():
        try:
            config_state = store.check_ready()
            storage = 'ok'
        except (sqlite3.Error, OSError):
            config_state, storage = 'unknown', 'error'
        running = app.state.processor.is_alive()
        ok = running and storage == 'ok' and config_state in ('ok', 'fallback')
        return JSONResponse({'ready': ok, 'config': config_state, 'storage': storage,
                             'processor': 'ok' if running else 'stopped'}, status_code=200 if ok else 503)

    admin = APIRouter(prefix='/api/admin', dependencies=[Depends(auth.require_admin)])
    hooks = APIRouter(prefix='/hooks', dependencies=[Depends(auth.require_initialized)])
    admin.include_router(auth.admin)
    admin.include_router(channels.admin)
    admin.include_router(nwt_admin.admin)
    admin.include_router(config.admin)
    admin.include_router(sources.admin)
    admin.include_router(templates.admin)
    admin.include_router(people.admin)
    admin.include_router(targets.admin)
    admin.include_router(rules.admin)
    with store.transaction() as db:
        sources.initialize(db)
        events.initialize(db)
        notification_controls.initialize(db)
        replay.initialize(db)
        nwt_admin.initialize(db)
        channels.initialize(db, store)
        deliveries.initialize(db, store)
    admin.include_router(deliveries.admin)
    admin.include_router(notification_controls.admin)
    admin.include_router(resend.admin)
    admin.include_router(trace.admin)
    admin.include_router(replay.admin)
    hooks.include_router(sources.hooks)
    logs.install(app, [f'外置来源 {folder} · {error}' for folder, error in app.state.source_errors.items()]
                 + [f'外置渠道 {folder} · {error}' for folder, error in app.state.channel_errors.items()])
    admin.include_router(logs.admin)
    admin.include_router(retention.admin)

    admin.include_router(overview.admin)

    @admin.get('/settings')
    def settings():
        return {'gateway_name': store.read_config()['gateway_name']}

    @admin.put('/settings')
    def save_settings(request: Request, value: _Settings):
        with store.transaction() as db:
            config = store.read_config()
            config.update(value.model_dump())
            store.audit(db, request.state.actor, 'settings')
            store.write_config(config)
        return value

    @admin.get('/audit')
    def audit():
        with store.transaction(write=False) as db:
            # 首屏只展示最近 100 次操作，避免读出完整历史。
            rows = db.execute('SELECT * FROM audit ORDER BY id DESC LIMIT 100')
            result = []
            for row in rows:
                entry = dict(row) | {'success': bool(row['success'])}
                details = entry.pop('details')
                if details is not None:
                    entry['details'] = json.loads(details)
                result.append(entry)
            return result

    app.include_router(auth.router)
    app.include_router(admin)
    app.include_router(hooks)
    return app
