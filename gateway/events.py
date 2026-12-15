"""持久化统一事件信封和处理状态，向管理员提供事件处理记录。"""

import json
import sqlite3
from datetime import UTC, datetime
from uuid import uuid4

from fastapi import APIRouter, Request

from . import deliveries, notification_controls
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
    columns = {row['name'] for row in db.execute('PRAGMA table_info(events)')}
    if 'closed_scopes' not in columns:
        db.execute("ALTER TABLE events ADD COLUMN closed_scopes TEXT NOT NULL DEFAULT '[]'")
    if 'control_event_type' not in columns:
        db.execute('ALTER TABLE events ADD COLUMN control_event_type TEXT')
    db.execute("CREATE INDEX IF NOT EXISTS pending_events ON events(status) WHERE status='pending'")


def accept(db: sqlite3.Connection, source_id: str, event: dict, sensitive_fields: list[str]) -> dict:
    """在 db 事务中登记 source_id 的事件，按 sensitive_fields 脱敏并返回回执；写入失败透传。"""
    # 用原始业务身份去重，只把脱敏后的信封写入处理记录，避免不同事件因字段遮蔽而合并。
    envelope = json.dumps(redact(event, sensitive_fields))
    # 重投只增加计数，不替换初次收到的内容、追踪 ID 或处理状态。
    row = db.execute('''INSERT INTO events(trace_id, source_id, event_id, received_at, envelope, closed_scopes, control_event_type)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(source_id, event_id) DO UPDATE SET duplicates=duplicates+1
                        RETURNING trace_id, duplicates''',
                     (uuid4().hex, source_id, event['event_id'], datetime.now(UTC).isoformat(),
                      envelope, json.dumps(notification_controls.closed_scopes(db)), event['type'])).fetchone()
    return {'trace_id': row['trace_id'], 'duplicate': row['duplicates'] > 0}


def _envelope(row):
    return json.loads(row['envelope']) | {'source_id': row['source_id']}


def load_envelope(db: sqlite3.Connection, trace_id: str) -> dict | None:
    """从调用方事务按 trace_id 取脱敏事件信封，不含原始去重键或旧处理结果。

    供模板预览、规则模拟和正式重放共用；记录不存在返回 None，存储异常透传。
    """
    row = db.execute('SELECT source_id, envelope FROM events WHERE trace_id=?', (trace_id,)).fetchone()
    return _envelope(row) if row else None


def plan_deliveries(db: sqlite3.Connection, event: dict, config: dict, kind: str,
                    received_closed: tuple | list = ()) -> dict:
    """在 db 当前快照中按 config 与关闭范围求值；kind 是可信事件类型，received_closed 是接收时的关闭范围。返回计划，校验或读取异常透传。"""
    from . import rules

    closed = {tuple(scope) for scope in received_closed}
    closed.update(notification_controls.closed_scopes(db))

    def is_closed(channel_id, rule_id):
        return notification_controls.matches_closed(closed, source_id=event['source_id'],
            event_type=kind, channel_id=channel_id, rule_id=rule_id)

    return rules.evaluate(event | {'type': kind}, config, is_closed=is_closed)


def enqueue_plan(db: sqlite3.Connection, trace_id: str, event: dict, plan: dict) -> list[str]:
    """在调用方写事务 db 中为 trace_id 持久化 plan，返回新投递标识；失败时由事务回滚。"""
    return [deliveries.enqueue(db, trace_id, task['channel_id'], task['address'], task['message'],
                               subject=task['subject'], source_id=event['source_id'],
                               event_type=event['type'], rule_id=task['rule_id']) for task in plan['tasks']]


def process_pending(store: Store) -> None:
    """在 store 中结算待处理事件；无返回值，事务失败透传且保留待处理状态。"""
    with store.transaction() as db:
        config = store.read_config()
        rows = db.execute("SELECT * FROM events WHERE status='pending'").fetchall()
        for row in rows:
            event = _envelope(row)
            kind = row['control_event_type'] or event['type']
            plan = plan_deliveries(db, event, config, kind, json.loads(row['closed_scopes']))
            # 事件结算与整批任务入库不可拆分，否则两者之间强停会漏发或重复建任务。
            enqueue_plan(db, row['trace_id'], event | {'type': kind}, plan)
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
            record.pop('closed_scopes')
            record.pop('control_event_type')
            result = record.pop('rule_results')
            record['rule_results'] = json.loads(result) if result else []
            records.append(json.loads(record.pop('envelope')) | record)
        return records
