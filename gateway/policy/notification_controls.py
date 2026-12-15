"""持久化运行时通知控制；预览、取消与队列领取共享同一个事务边界。"""

import hashlib
import json
import sqlite3
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from gateway.runtime.store import Store

admin = APIRouter(prefix='/notification-controls')
_WAITING = "(d.status='pending' OR d.next_retry_at IS NOT NULL)"
_SCOPE_KEY = {'global': "''", 'source': 'd.source_id', 'event_type': 'd.event_type',
              'channel': 'd.channel_id', 'rule': 'd.rule_id'}


class _Scope(BaseModel, extra='forbid', str_strip_whitespace=True):
    scope: Literal['global', 'source', 'event_type', 'channel', 'rule']
    key: str = Field(default='', max_length=256)


class _Change(_Scope):
    mode: Literal['open', 'paused', 'closed']
    confirmation: str | None = Field(default=None, max_length=64)


def initialize(db: sqlite3.Connection) -> None:
    """在启动事务 db 建立运行状态表，不向配置文件写入；存储错误透传。"""
    db.execute('''CREATE TABLE IF NOT EXISTS notification_controls (
        scope TEXT NOT NULL, key TEXT NOT NULL, mode TEXT NOT NULL, PRIMARY KEY(scope, key))''')


def closed_scopes(db: sqlite3.Connection) -> list[tuple[str, str]]:
    """在 db 中读取已关闭范围，用于锁定事件接收时的决定；存储错误透传。"""
    return [(row['scope'], row['key']) for row in db.execute(
        "SELECT scope,key FROM notification_controls WHERE mode='closed'")]


def matches_closed(scopes, *, source_id, event_type, channel_id, rule_id) -> bool:
    """判断任务的四项归属或全局是否命中关闭范围 scopes；范围集合必须可迭代。"""
    return any(item in scopes for item in (('global', ''), ('source', source_id),
               ('event_type', event_type), ('channel', channel_id), ('rule', rule_id)))


def control_predicate(mode: Literal['closed', 'paused'] | None = None) -> str:
    """返回作用于 deliveries 别名 d 的 SQLite 条件；mode 为空时命中任一控制状态。"""
    scopes = ' OR '.join(f"(c.scope='{scope}' AND c.key={column})" for scope, column in _SCOPE_KEY.items())
    condition = f" AND c.mode='{mode}'" if mode in ('closed', 'paused') else ''
    return f'EXISTS (SELECT 1 FROM notification_controls c WHERE ({scopes}){condition})'


def delivery_mode(db: sqlite3.Connection, delivery_id: str) -> str:
    """在当前事务读取原任务的有效控制状态，关闭优先于暂停；任务不存在返回 open，查询错误透传。"""
    row = db.execute(f'''SELECT CASE WHEN {control_predicate('closed')} THEN 'closed'
                         WHEN {control_predicate('paused')} THEN 'paused' ELSE 'open' END AS mode
                         FROM deliveries d WHERE d.delivery_id=?''', (delivery_id,)).fetchone()
    return row['mode'] if row else 'open'


def _validate(scope):
    if (scope.scope == 'global') != (scope.key == ''):
        raise HTTPException(422, '全局不填标识，其他范围必须填写标识')


def _selection(scope):
    return ('1=1', ()) if scope.scope == 'global' else (f'{_SCOPE_KEY[scope.scope]}=?', (scope.key,))


def _preview(db, scope):
    predicate, params = _selection(scope)
    ids = [row[0] for row in db.execute(f'''SELECT d.delivery_id FROM deliveries d
        WHERE {_WAITING} AND {predicate} ORDER BY d.delivery_id''', params)]
    # 只比较数量会把并发替换成另一批同样多的任务误当成已确认的范围。
    fingerprint = hashlib.sha256(json.dumps([scope.scope, scope.key, ids]).encode()).hexdigest()
    return {'cancel_count': len(ids), 'confirmation': fingerprint}


@admin.get('')
def _list(request: Request):
    with request.app.state.store.transaction(write=False) as db:
        return [dict(row) for row in db.execute('SELECT * FROM notification_controls ORDER BY scope,key')]


@admin.post('/preview')
def _preview_close(request: Request, scope: _Scope):
    store = request.app.state.store
    with store.transaction(write=False) as db:
        _validate(scope)
        return _preview(db, scope)


@admin.put('')
def _change(request: Request, change: _Change):
    store = request.app.state.store
    with store.transaction() as db:
        _validate(change)
        cancelled = 0
        if change.mode == 'closed':
            if not change.confirmation:
                raise HTTPException(422, '请先预览并确认取消数量')
            preview = _preview(db, change)
            if change.confirmation != preview['confirmation']:
                raise HTTPException(409, '待取消任务已变化，请重新预览')
            predicate, params = _selection(change)
            cancelled = db.execute(f'''UPDATE deliveries AS d
                SET status='cancelled', next_retry_at=NULL, cancellation_reason=?
                WHERE {_WAITING} AND {predicate}''', (_describe(change.scope, change.key), *params)).rowcount
            # 已领取的请求不能撤回，但完成后不能因重新开启而自动产生重试。
            db.execute(f'''UPDATE deliveries AS d SET suppress_retry=1
                WHERE d.status='sending' AND {predicate}''', params)
            # 已接收尚未结算的事件也不能在一次快速重开后追发。
            for event in db.execute("SELECT trace_id,closed_scopes FROM events WHERE status='pending'").fetchall():
                scopes = json.loads(event['closed_scopes'])
                scope = [change.scope, change.key]
                if scope not in scopes:
                    db.execute('UPDATE events SET closed_scopes=? WHERE trace_id=?',
                               (json.dumps([*scopes, scope]), event['trace_id']))
        if change.mode == 'open':
            db.execute('DELETE FROM notification_controls WHERE scope=? AND key=?', (change.scope, change.key))
        else:
            db.execute('''INSERT INTO notification_controls(scope,key,mode) VALUES (?,?,?)
                          ON CONFLICT(scope,key) DO UPDATE SET mode=excluded.mode''',
                       (change.scope, change.key, change.mode))
        action = {'closed': 'close', 'paused': 'pause', 'open': 'open'}[change.mode]
        Store.audit(db, request.state.actor, f'notification_control.{action}', details={
            'scope': change.scope, 'key': change.key, 'cancelled': cancelled})
    request.app.state.wake.set()
    return {'scope': change.scope, 'key': change.key, 'mode': change.mode, 'cancelled': cancelled}


def _describe(scope, key):
    title = {'global': '全局', 'source': '事件源', 'event_type': '事件类型', 'channel': '渠道', 'rule': '规则'}[scope]
    return f'{title}{f"（{key}）" if key else ""}已关闭通知'
