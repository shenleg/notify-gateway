"""装配网关的公共入口、受保护的管理接口和事件源接入入口。"""

import os
from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import auth, channels, config, events, logs, sources
from .config_schema import ConfigError
from .store import Store


class _Settings(BaseModel, extra='forbid', str_strip_whitespace=True):
    gateway_name: str = Field(min_length=1, max_length=64)


def create_app() -> FastAPI:
    """创建单机应用；从 GATEWAY_HOME 加载持久化状态，存储异常时启动失败。"""
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    store = app.state.store = Store(Path(os.getenv('GATEWAY_HOME', 'runtime')))

    store.register_config('gateway_name', lambda value: _Settings(gateway_name=value))
    store.register_config('sensitive_fields', logs.validate_config)
    store.register_instance('sources', 'gitea', sources.validate_config)
    store.register_instance('channels', 'webhook', channels.validate_config)
    store.register_config_check(sources.check_secrets)
    store.register_config_check(channels.check_tokens)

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

    admin = APIRouter(prefix='/api/admin', dependencies=[Depends(auth.require_admin)])
    hooks = APIRouter(prefix='/hooks', dependencies=[Depends(auth.require_initialized)])
    admin.include_router(auth.admin)
    admin.include_router(channels.admin)
    admin.include_router(config.admin)
    admin.include_router(sources.admin)
    with store.transaction() as db:
        sources.initialize(db)
        events.initialize(db)
        channels.initialize(db, store.read_config())
    # 进程可能在返回成功后、后台任务开始前中断，按持久化状态恢复。
    events.process_pending(store)
    admin.include_router(events.admin)
    hooks.include_router(sources.hooks)
    logs.install(app)
    admin.include_router(logs.admin)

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
            return [dict(row) | {'success': bool(row['success'])} for row in rows]

    app.include_router(auth.router)
    app.include_router(admin)
    app.include_router(hooks)
    return app
