"""持久化统一事件信封和处理状态，向管理员提供事件处理记录。"""

import json
import sqlite3
from datetime import UTC, datetime
from uuid import uuid4

from fastapi import APIRouter, Request

from .store import Store

admin = APIRouter()


def initialize(db: sqlite3.Connection) -> None:
    """在启动事务 db 中建立事件表；无返回值，存储错误透传。"""
    db.execute('''CREATE TABLE IF NOT EXISTS events (
        trace_id TEXT PRIMARY KEY, source_id TEXT NOT NULL, event_id TEXT NOT NULL,
        received_at TEXT NOT NULL, envelope TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending', reason TEXT,
        duplicates INTEGER NOT NULL DEFAULT 0, UNIQUE(source_id, event_id))''')
    db.execute("CREATE INDEX IF NOT EXISTS pending_events ON events(status) WHERE status='pending'")


def accept(db: sqlite3.Connection, source_id: str, event: dict) -> dict:
    """在调用方事务 db 中登记可信实例 source_id 的业务事件，返回接收回执；写入失败透传。"""
    # 重投只增加计数，不替换初次收到的内容、追踪 ID 或处理状态。
    row = db.execute('''INSERT INTO events(trace_id, source_id, event_id, received_at, envelope)
                        VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT(source_id, event_id) DO UPDATE SET duplicates=duplicates+1
                        RETURNING trace_id, duplicates''',
                     (uuid4().hex, source_id, event['event_id'], datetime.now(UTC).isoformat(),
                      json.dumps(event))).fetchone()
    return {'trace_id': row['trace_id'], 'duplicate': row['duplicates'] > 0}


def process_pending(store: Store) -> None:
    """在 store 中结算待处理事件；无返回值，事务失败透传且保留待处理状态。"""
    with store.transaction() as db:
        # 当前没有已启用的路由规则；未匹配不等于发送失败。
        db.execute("""UPDATE events SET status='unmatched', reason='未匹配任何路由规则'
                      WHERE status='pending'""")


@admin.get('/events')
def _list(request: Request):
    with request.app.state.store.transaction(write=False) as db:
        # 与操作记录首屏一致，只加载最近 100 条。
        rows = db.execute('SELECT * FROM events ORDER BY rowid DESC LIMIT 100')
        records = []
        for row in rows:
            record = dict(row)
            records.append(json.loads(record.pop('envelope')) | record)
        return records
