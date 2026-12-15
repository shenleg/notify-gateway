"""持久化统一事件信封和处理状态，向管理员提供事件处理记录。"""

import json
import sqlite3
from datetime import UTC, datetime
from hashlib import sha256
from uuid import uuid4

from fastapi import APIRouter, Request

from . import deliveries, rules
from .logs import redact
from .store import Store

admin = APIRouter()


def initialize(db: sqlite3.Connection) -> None:
    """在启动事务 db 中建立事件表；无返回值，存储错误透传。"""
    db.execute('''CREATE TABLE IF NOT EXISTS events (
        trace_id TEXT PRIMARY KEY, source_id TEXT NOT NULL, event_id TEXT NOT NULL,
        received_at TEXT NOT NULL, envelope TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending', reason TEXT, rule_results TEXT,
        duplicates INTEGER NOT NULL DEFAULT 0, UNIQUE(source_id, event_id))''')
    if 'rule_results' not in {row['name'] for row in db.execute('PRAGMA table_info(events)')}:
        # 已结算事件没有逐条结果；保留旧原因，不用当前配置重算历史。
        db.execute('ALTER TABLE events ADD COLUMN rule_results TEXT')
    db.execute("CREATE INDEX IF NOT EXISTS pending_events ON events(status) WHERE status='pending'")
    db.execute('CREATE INDEX IF NOT EXISTS event_retention_age ON events(received_at)')
    db.execute('''CREATE TABLE IF NOT EXISTS event_receipts (
        source_id TEXT NOT NULL, event_key TEXT NOT NULL, trace_id TEXT NOT NULL,
        PRIMARY KEY (source_id, event_key))''')


def preserve_receipts(db: sqlite3.Connection) -> None:
    """为 db 中本轮选中的过期事件保留最小去重凭据；无返回值，写入错误透传。"""
    rows = db.execute('''SELECT source_id, event_id, trace_id FROM events
                         JOIN expired_traces USING (trace_id)''')
    # 清理历史不改变接入幂等性；只保留身份摘要和原追踪 ID，不保留业务报文。
    db.executemany('INSERT INTO event_receipts(source_id, event_key, trace_id) VALUES (?, ?, ?)',
                   ((row['source_id'], _event_key(row['event_id']), row['trace_id']) for row in rows))


def _event_key(event_id: str) -> str:
    return sha256(event_id.encode()).hexdigest()


def accept(db: sqlite3.Connection, source_id: str, event: dict, sensitive_fields: list[str]) -> dict:
    """在 db 事务中登记 source_id 的事件，按 sensitive_fields 脱敏并返回回执；写入失败透传。"""
    # 用原始业务身份去重，只把脱敏后的信封写入处理记录，避免不同事件因字段遮蔽而合并。
    receipt = db.execute('SELECT trace_id FROM event_receipts WHERE source_id=? AND event_key=?',
                         (source_id, _event_key(event['event_id']))).fetchone()
    if receipt:
        return {'trace_id': receipt['trace_id'], 'duplicate': True}
    envelope = json.dumps(redact(event, sensitive_fields))
    # 重投只增加计数，不替换初次收到的内容、追踪 ID 或处理状态。
    row = db.execute('''INSERT INTO events(trace_id, source_id, event_id, received_at, envelope)
                        VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT(source_id, event_id) DO UPDATE SET duplicates=duplicates+1
                        RETURNING trace_id, duplicates''',
                     (uuid4().hex, source_id, event['event_id'], datetime.now(UTC).isoformat(),
                      envelope)).fetchone()
    return {'trace_id': row['trace_id'], 'duplicate': row['duplicates'] > 0}


def process_pending(store: Store) -> None:
    """在 store 中结算待处理事件；无返回值，事务失败透传且保留待处理状态。"""
    with store.transaction() as db:
        config = store.read_config()
        rows = db.execute("SELECT * FROM events WHERE status='pending'").fetchall()
        for row in rows:
            event = json.loads(row['envelope']) | {'source_id': row['source_id']}
            plan = rules.evaluate(event, config)
            # 事件结算与整批任务入库不可拆分，否则两者之间强停会漏发或重复建任务。
            for task in plan['tasks']:
                deliveries.enqueue(db, row['trace_id'], task['channel_id'], task['address'],
                                   task['message'], subject=task['subject'])
            db.execute('UPDATE events SET status=?, reason=?, rule_results=? WHERE trace_id=?',
                       (plan['status'], plan['reason'], json.dumps(plan['results']), row['trace_id']))


@admin.get('/events')
def _list(request: Request):
    with request.app.state.store.transaction(write=False) as db:
        # 与操作记录首屏一致，只加载最近 100 条。
        rows = db.execute('SELECT * FROM events ORDER BY rowid DESC LIMIT 100')
        records = []
        for row in rows:
            record = dict(row)
            result = record.pop('rule_results')
            record['rule_results'] = json.loads(result) if result else []
            records.append(json.loads(record.pop('envelope')) | record)
        return records
