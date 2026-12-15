"""保存统一事件、脱敏原始报文和历史处理结果。"""

import json
import sqlite3
from datetime import UTC, datetime
from uuid import uuid4

from . import deliveries, rules
from .logs import redact
from .store import Store


def initialize(db: sqlite3.Connection) -> None:
    """在启动事务 db 中建立事件表；无返回值，存储错误透传。"""
    db.execute('''CREATE TABLE IF NOT EXISTS events (
        trace_id TEXT PRIMARY KEY, source_id TEXT NOT NULL, event_id TEXT NOT NULL,
        received_at TEXT NOT NULL, envelope TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending', reason TEXT, rule_results TEXT,
        duplicates INTEGER NOT NULL DEFAULT 0, UNIQUE(source_id, event_id))''')
    # 旧事件没有报文和规则快照，不按当前配置伪造历史。
    columns = {row['name'] for row in db.execute('PRAGMA table_info(events)')}
    for column in ('rule_results', 'source_type', 'raw_payload', 'processed_at', 'outcome', 'duplicate_at'):
        if column not in columns:
            db.execute(f'ALTER TABLE events ADD COLUMN {column} TEXT')
    db.execute("CREATE INDEX IF NOT EXISTS pending_events ON events(status) WHERE status='pending'")


def accept(db: sqlite3.Connection, source_id: str, event: dict, sensitive_fields: list[str],
           *, source_type: str, body: bytes) -> dict:
    """在 db 中登记来源和事件，脱敏可解析的原始 body，返回回执；存储失败透传。"""
    envelope = json.dumps(redact(event, sensitive_fields))
    raw = None
    try:
        payload = json.loads(body)
        # 不保存无法结构化脱敏的非 JSON 报文或任何入站请求头。
        if isinstance(payload, (dict, list)):
            raw = json.dumps(redact(payload, sensitive_fields))
    except (ValueError, RecursionError):
        pass
    # 以原始业务身份去重；重投不替换首次收到的报文、追踪 ID 或处理状态。
    row = db.execute('''INSERT INTO events(trace_id, source_id, event_id, received_at, envelope, source_type, raw_payload)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(source_id, event_id) DO UPDATE SET duplicates=duplicates+1,
                            duplicate_at=excluded.received_at
                        RETURNING trace_id, duplicates''',
                     (uuid4().hex, source_id, event['event_id'], datetime.now(UTC).isoformat(),
                      envelope, source_type, raw)).fetchone()
    return {'trace_id': row['trace_id'], 'duplicate': row['duplicates'] > 0}


def process_pending(store: Store) -> None:
    """在 store 中结算待处理事件；无返回值，事务失败透传且保留待处理状态。"""
    with store.transaction() as db:
        config = store.read_config()
        rows = db.execute("SELECT trace_id, source_id, envelope FROM events WHERE status='pending'").fetchall()
        for row in rows:
            event = json.loads(row['envelope']) | {'source_id': row['source_id']}
            plan = rules.evaluate(event, config)
            processed_at = datetime.now(UTC).isoformat()
            outcome = plan['status']
            if outcome == 'unmatched' and any(r['rule_id'] == 'push_rule' and event['type'] == 'gitea.push'
                                              for r in plan['results']):
                outcome = 'filtered'
            elif outcome == 'matched' and not plan['tasks']:
                outcome = 'failed' if any(r.get('render_failed') for r in plan['results']) else 'channel_unavailable'
            # 事件结算与整批任务入库不可拆分，否则两者之间强停会漏发或重复建任务。
            for task in plan['tasks']:
                deliveries.enqueue(db, row['trace_id'], task['channel_id'], task['address'],
                                   task['message'], subject=task['subject'], channel_type=task['channel_type'],
                                   rule_id=task['rule_id'])
            db.execute('''UPDATE events SET status=?, reason=?, rule_results=?, processed_at=?, outcome=?
                          WHERE trace_id=?''', (plan['status'], plan['reason'],
                       json.dumps(redact(plan['results'], store.sensitive_fields)), processed_at, outcome, row['trace_id']))
