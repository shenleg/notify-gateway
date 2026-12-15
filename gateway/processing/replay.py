"""预览历史事件的正式投递，确认后原子登记重放结果和投递任务。"""

import hmac
import json
import sqlite3
from datetime import UTC, datetime
from secrets import token_bytes
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from gateway.records.logs import redact
from gateway.runtime.store import Store
from . import events

admin = APIRouter(prefix='/events/{trace_id}/replay')
# 未确认的预览不落库；进程重启后须重新预览，已确认的结果由 SQLite 保留。
_preview_key = token_bytes(32)


class _Confirmation(BaseModel, extra='forbid'):
    preview_token: str = Field(pattern=r'^[0-9a-f]{32}\.[0-9a-f]{64}$')


def initialize(db: sqlite3.Connection) -> None:
    """在启动事务 db 中建立重放记录表及追踪索引；无返回值，存储错误透传。"""
    db.execute('''CREATE TABLE IF NOT EXISTS event_replays (
        id TEXT PRIMARY KEY, trace_id TEXT NOT NULL, confirmed_at TEXT NOT NULL,
        actor TEXT NOT NULL, reason TEXT NOT NULL, delivery_ids TEXT NOT NULL)''')
    db.execute('CREATE INDEX IF NOT EXISTS trace_replays ON event_replays(trace_id)')


def _plan(db, store, trace_id):
    config = store.read_config()
    event = events.load_envelope(db, trace_id, config.get('sensitive_fields', []))
    if event is None:
        raise HTTPException(404, '历史事件不存在')
    original = db.execute('SELECT status, control_event_type FROM events WHERE trace_id=?', (trace_id,)).fetchone()
    if original['status'] in ('pending', 'recovery_hold'):
        raise HTTPException(409, '原事件尚未结算，不能重放')
    kind = original['control_event_type'] or event['type']
    # 显式重放只采用当前控制状态，不继承首次接收时的关闭决定。
    plan = events.plan_deliveries(db, event, config, kind)
    snapshots = {tuple(row) for row in db.execute('''
        SELECT d.channel_id, d.address, d.message, d.subject, d.target_kind, d.target_id FROM deliveries d
        JOIN notifications n USING (notification_id) WHERE n.trace_id=?''', (trace_id,))}
    # 内网通同一服务地址可对应多个单聊和群聊；只标记原目标相同的历史任务。
    for task in plan['tasks']:
        task['potential_duplicate'] = tuple(task.get(key) for key in (
            'channel_id', 'address', 'message', 'subject', 'target_kind', 'target_id',
        )) in snapshots
    return event, kind, plan, config.get('sensitive_fields', [])


def _token(trace_id, replay_id, plan, fields):
    snapshot = json.dumps([trace_id, replay_id, plan, fields], sort_keys=True, ensure_ascii=False).encode()
    return f'{replay_id}.{hmac.digest(_preview_key, snapshot, "sha256").hex()}'


@admin.post('/preview')
def _preview(request: Request, trace_id: str):
    store = request.app.state.store
    with store.transaction(write=False) as db:
        _, _, plan, fields = _plan(db, store, trace_id)
    public = {key: value for key, value in plan.items() if key not in ('body_settings', 'body_event')}
    return redact(public, fields) | {
        'preview_token': _token(trace_id, uuid4().hex, plan, fields),
    }


@admin.post('/confirm', status_code=202)
def _confirm(request: Request, trace_id: str, choice: _Confirmation):
    store = request.app.state.store
    replay_id = choice.preview_token.split('.')[0]
    with store.transaction() as db:
        if db.execute('SELECT 1 FROM event_replays WHERE id=?', (replay_id,)).fetchone():
            raise HTTPException(409, '此预览已确认')
        event, kind, plan, fields = _plan(db, store, trace_id)
        # 配置或潜在重复变化时，必须重新展示结果，不能确认管理员未看到的内容。
        if not hmac.compare_digest(choice.preview_token, _token(trace_id, replay_id, plan, fields)):
            raise HTTPException(409, '重放预览已失效，请重新预览')
        if not plan['tasks']:
            raise HTTPException(422, '当前策略没有可创建的投递任务')
        delivery_ids = events.enqueue_plan(db, trace_id, event, kind, plan)
        completed = datetime.now(UTC).isoformat()
        db.execute('INSERT INTO event_replays VALUES (?, ?, ?, ?, ?, ?)',
                   (replay_id, trace_id, completed, request.state.actor, plan['reason'], json.dumps(delivery_ids)))
        Store.audit(db, request.state.actor, 'events.replay')
    request.app.state.wake.set()
    return {'trace_id': trace_id, 'delivery_ids': delivery_ids}


@admin.get('')
def _history(request: Request, trace_id: str):
    store = request.app.state.store
    with store.transaction(write=False) as db:
        rows = db.execute('SELECT * FROM event_replays WHERE trace_id=? ORDER BY rowid DESC', (trace_id,))
        records = [dict(row) | {'delivery_ids': json.loads(row['delivery_ids'])} for row in rows]
        return redact(records, store.read_config().get('sensitive_fields', []))
