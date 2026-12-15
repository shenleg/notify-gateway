"""管理可查询的运行日志；管理操作仍与业务变更一起提交至 Store.audit。"""

import asyncio
import json
import sqlite3
import sys
from collections.abc import Iterable
from contextlib import closing
from datetime import UTC, datetime
from functools import partial
from itertools import islice
from pathlib import Path
from time import perf_counter

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .record_query import export_response, list_response, matches_keyword, time_filters


admin = APIRouter()
_COLUMNS = {
    'system': ('id', 'time', 'level', 'message', 'trace_id'),
    'audit': ('id', 'time', 'actor', 'action', 'success', 'details'),
    'access': ('id', 'time', 'method', 'path', 'status', 'duration_ms', 'trace_id'),
}
_EXACT = {'system': ('level', 'trace_id'), 'audit': ('actor', 'action', 'success'),
          'access': ('method', 'status', 'trace_id')}
_AUTH_FIELDS = ('authorization', 'cookie', 'password', 'passwd', 'secret', 'token', 'signature',
                'apikey', 'privatekey', 'accesskey', 'credential', 'session', '密码', '密钥', '凭据')


def _normalize(key: str) -> str:
    # 统一 HTTP 头、snake_case 和 camelCase 的拼写差异。
    return ''.join(char for char in key.casefold() if char.isalnum())


def redact(value: object, sensitive_fields: Iterable[str] = ()) -> object:
    """返回 JSON 值的脱敏副本；sensitive_fields 为额外字段名，非字符串键会引发 AttributeError。

    在序列化前调用；只处理结构化字段，不应用本函数放行任意异常文本或完整请求。
    """
    extras = {_normalize(field) for field in sensitive_fields}

    def clean(item):
        if isinstance(item, list):
            return [clean(entry) for entry in item]
        if isinstance(item, dict):
            result = {}
            for key, content in item.items():
                name = _normalize(key)
                sensitive = name in extras or any(part in name for part in _AUTH_FIELDS)
                result[key] = '***' if sensitive else clean(content)
            return result
        return item

    return clean(value)


class _Settings(BaseModel, extra='forbid', str_strip_whitespace=True):
    # 控制每条记录的字段匹配开销，足以容纳常见业务扩展字段。
    sensitive_fields: list[str] = Field(max_length=128)


def validate_config(value: list[str]) -> None:
    """检查日志字段 value 是否可用于脱敏；成功无返回值，格式不合法抛出 ValueError。"""
    fields = _Settings(sensitive_fields=value).sensitive_fields
    if any(not _normalize(key) or ',' in key or '，' in key for key in fields):
        raise ValueError('请填写有效的字段名')


@admin.get('/logs/settings')
def _settings(request: Request):
    return {'sensitive_fields': request.app.state.sensitive_fields}


@admin.put('/logs/settings')
def _save_settings(request: Request, settings: _Settings):
    fields = list(dict.fromkeys(settings.sensitive_fields))
    store = request.app.state.store
    with store.transaction() as db:
        config = store.read_config()
        config['sensitive_fields'] = fields
        store.audit(db, request.state.actor, 'log_settings')
        store.write_config(config)
    return {'sensitive_fields': fields}


def install(app: FastAPI, startup_errors: Iterable[str] = ()) -> None:
    """为 app 初始化访问记录并保存安全的启动诊断 startup_errors；目录或数据库异常透传。"""
    home = app.state.store.home
    app.state.sensitive_fields = app.state.store.sensitive_fields
    with closing(_connect(home)) as db, db:
        db.execute('''CREATE TABLE IF NOT EXISTS access (
            id INTEGER PRIMARY KEY, time TEXT NOT NULL, method TEXT NOT NULL,
            path TEXT NOT NULL, status INTEGER NOT NULL, duration_ms REAL NOT NULL)''')
        db.execute('''CREATE TABLE IF NOT EXISTS system (
            id INTEGER PRIMARY KEY, time TEXT NOT NULL, level TEXT NOT NULL, message TEXT NOT NULL)''')
        for table in ('access', 'system'):
            if 'trace_id' not in {row['name'] for row in db.execute(f'PRAGMA table_info({table})')}:
                db.execute(f'ALTER TABLE {table} ADD COLUMN trace_id TEXT')
            db.execute(f'CREATE INDEX IF NOT EXISTS {table}_trace ON {table}(trace_id)')
        started = datetime.now(UTC).isoformat()
        db.execute('INSERT INTO system(time, level, message) VALUES (?, ?, ?)',
                   (started, 'INFO', '网关启动'))
        db.executemany('INSERT INTO system(time, level, message) VALUES (?, ?, ?)',
                       [(started, 'ERROR', message) for message in startup_errors])
        # 保留离线部署的文本启动标记，与管理界面使用同一时间戳。
        with (home / 'logs/system.log').open('a') as log:
            log.write(f'{started} 网关启动\n')

    @app.middleware('http')
    async def record(request: Request, call_next):
        start = perf_counter()
        error = None
        try:
            response = await call_next(request)
        except Exception as exc:
            # 异常正文和堆栈可能携带原始报文、连接串，不能原样交给服务端错误日志。
            error = type(exc).__name__
            # 仅入站 Webhook 需要显式告知上报方存储故障可重试，管理接口沿用通用错误响应。
            if isinstance(exc, sqlite3.OperationalError) and request.scope['path'].startswith('/hooks/'):
                response = JSONResponse({'detail': '存储暂不可用，请稍后重试'}, status_code=503)
            else:
                response = JSONResponse({'detail': '网关内部错误，请查看系统日志'}, status_code=500)
            response.headers['Cache-Control'] = 'no-store'
        # 不记录成功的日志读取，否则轮询本身会不断改变查询结果。
        # ASGI 已解码路径，误编码的查询串和片段可能仍含认证材料。
        path = request.scope['path'].partition('?')[0].partition('#')[0]
        if not (request.method == 'GET' and response.status_code == 200 and
                (path.startswith('/api/admin/logs/') or path == '/api/admin/audit' or
                 (path in ('/api/admin/events', '/api/admin/deliveries') and 'page' in request.query_params))):
            elapsed = (perf_counter() - start) * 1000
            diagnostic = {'method': request.method, 'path': path}
            if error:
                diagnostic['error'] = error
            safe = redact(diagnostic, app.state.sensitive_fields)
            try:
                await asyncio.to_thread(_write_access, home, safe['method'], safe['path'],
                                        response.status_code, elapsed, safe.get('error'),
                                        getattr(request.state, 'trace_id', None))
            except sqlite3.Error:
                # 管理审计已随业务事务提交；独立访问日志故障不能让客户端重试已成功的动作。
                print('运行日志写入失败，请检查日志目录', file=sys.stderr)
        return response


def _write_access(home, method, path, status, elapsed, error, trace_id):
    # 严格白名单，不读取请求头、Cookie、查询串和正文。
    now = datetime.now(UTC).isoformat()
    with closing(_connect(home)) as db, db:
        db.execute('INSERT INTO access(time, method, path, status, duration_ms, trace_id) VALUES (?, ?, ?, ?, ?, ?)',
                   (now, method, path, status, round(elapsed, 2), trace_id))
        if status >= 500:
            message = f'{method} {path} · HTTP {status}'
            if error:
                message += f' · {error}'
            db.execute('INSERT INTO system(time, level, message, trace_id) VALUES (?, ?, ?, ?)',
                       (now, 'ERROR', message, trace_id))


def prune_history(home: Path, cutoff: str, business_counts: tuple[int, ...]) -> None:
    """清理 home 中早于 cutoff 的运行日志并汇总 business_counts；无返回值，存储错误透传。"""
    with closing(_connect(home)) as db, db:
        access = db.execute('DELETE FROM access WHERE time < ?', (cutoff,)).rowcount
        system = db.execute('DELETE FROM system WHERE time < ?', (cutoff,)).rowcount
        if any((*business_counts, access, system)):
            attempts, deliveries, notifications, events, audit, tests = business_counts
            message = (f'历史清理：事件 {events}，通知 {notifications}，投递 {deliveries}，尝试 {attempts}，'
                       f'操作 {audit}，渠道测试 {tests}，系统日志 {system}，访问日志 {access}')
            db.execute('INSERT INTO system(time, level, message) VALUES (?, ?, ?)',
                       (datetime.now(UTC).isoformat(), 'INFO', message))


def report_retention_error(home: Path) -> None:
    """向 home 的运行日志写入不含原始异常的固定诊断；无返回值，存储不可用时改写标准错误。"""
    report_worker_error(home, '历史清理未完成，将重试；请检查存储状态')


def report_worker_error(home: Path, message: str) -> None:
    """向 home 写入由后台处理器提供的固定脱敏诊断 message；无返回值，写入失败时改用标准错误。"""
    try:
        with closing(_connect(home)) as db, db:
            db.execute('INSERT INTO system(time, level, message) VALUES (?, ?, ?)',
                       (datetime.now(UTC).isoformat(), 'ERROR', message))
    except sqlite3.Error:
        print(message, file=sys.stderr)


def _connect(home: Path) -> sqlite3.Connection:
    # 运行日志不与事件接入、审计和凭据库竞争写锁。
    db = sqlite3.connect(home / 'logs/runtime.sqlite3')
    db.row_factory = sqlite3.Row
    return db


def _query_logs(store, kind, filters, *, limit, offset):
    connection = store.transaction(write=False) if kind == 'audit' else closing(_connect(store.home))
    with connection as db:
        clauses, params = time_filters('time', filters)
        for key in _EXACT[kind]:
            if key in filters:
                masked = redact({key: None}, store.sensitive_fields)[key] == '***'
                clauses.append(("'***'" if masked else key) + '=?')
                params.append(filters[key])
        sql = f'SELECT * FROM {kind}'
        if clauses:
            sql += ' WHERE ' + ' AND '.join(clauses)
        sql += ' ORDER BY id DESC'
        keyword = filters.get('q', '').strip().casefold()
        if not keyword:
            sql += ' LIMIT ? OFFSET ?'
            params.extend((-1 if limit is None else limit, offset))

        def safe_rows():
            for row in db.execute(sql, params):
                entry = dict(row)
                if kind == 'audit':
                    entry['success'] = bool(entry['success'])
                    if details := entry.pop('details'):
                        entry['details'] = json.loads(details)
                entry = redact(entry, store.sensitive_fields)
                if not keyword or matches_keyword(entry, keyword):
                    yield entry

        start = offset if keyword else 0
        return list(islice(safe_rows(), start, None if limit is None else start + limit))


def _log_list(request, kind):
    result = list_response(request, partial(_query_logs, request.app.state.store, kind))
    # 兼容旧的系统日志调用：最新一组按从旧到新顺序返回。
    return result[::-1] if kind == 'system' and isinstance(result, list) else result


def _log_export(request, kind):
    query = partial(_query_logs, request.app.state.store, kind)
    return export_response(request, kind, query, _COLUMNS[kind])


@admin.get('/logs/access')
def _access(request: Request):
    return _log_list(request, 'access')


@admin.get('/logs/access/export')
def _export_access(request: Request):
    return _log_export(request, 'access')


@admin.get('/logs/system')
def _system(request: Request):
    return _log_list(request, 'system')


@admin.get('/logs/system/export')
def _export_system(request: Request):
    return _log_export(request, 'system')


@admin.get('/audit')
def _audit(request: Request):
    return _log_list(request, 'audit')


@admin.get('/audit/export')
def _export_audit(request: Request):
    return _log_export(request, 'audit')


def for_trace(home: Path, trace_id: str) -> list[dict]:
    """返回 home 中与 trace_id 精确关联的访问和系统日志；查询失败透传。"""
    with closing(_connect(home)) as db:
        return [dict(row) | {'kind': kind} for kind in ('access', 'system')
                for row in db.execute(f'SELECT * FROM {kind} WHERE trace_id=? ORDER BY id', (trace_id,))]
