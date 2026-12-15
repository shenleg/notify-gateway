"""保存统一事件、脱敏原始报文和历史处理结果。"""

import json
import sqlite3
from datetime import UTC, datetime
from hashlib import sha256
from uuid import uuid4

from . import deliveries, notification_controls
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
    for column in ('rule_results', 'source_type', 'raw_payload', 'processed_at', 'outcome', 'duplicate_at', 'control_event_type'):
        if column not in columns:
            db.execute(f'ALTER TABLE events ADD COLUMN {column} TEXT')
    if 'closed_scopes' not in columns:
        db.execute("ALTER TABLE events ADD COLUMN closed_scopes TEXT NOT NULL DEFAULT '[]'")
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


def accept(db: sqlite3.Connection, source_id: str, event: dict, sensitive_fields: list[str],
           *, source_type: str, body: bytes) -> dict:
    """在 db 中登记来源和事件，脱敏可解析的原始 body，返回回执；存储失败透传。"""
    receipt = db.execute('SELECT trace_id FROM event_receipts WHERE source_id=? AND event_key=?',
                         (source_id, _event_key(event['event_id']))).fetchone()
    if receipt:
        return {'trace_id': receipt['trace_id'], 'duplicate': True}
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
    row = db.execute('''INSERT INTO events(trace_id, source_id, event_id, received_at, envelope, source_type,
                                            raw_payload, closed_scopes, control_event_type)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(source_id, event_id) DO UPDATE SET duplicates=duplicates+1,
                            duplicate_at=excluded.received_at
                        RETURNING trace_id, duplicates''',
                     (uuid4().hex, source_id, event['event_id'], datetime.now(UTC).isoformat(),
                      envelope, source_type, raw, json.dumps(notification_controls.closed_scopes(db)),
                      event['type'])).fetchone()
    return {'trace_id': row['trace_id'], 'duplicate': row['duplicates'] > 0}


def _envelope(row):
    return json.loads(row['envelope']) | {'source_id': row['source_id']}


def load_envelope(db: sqlite3.Connection, trace_id: str) -> dict | None:
    """从调用方事务按 trace_id 取脱敏事件信封，不含原始去重键或旧处理结果。

    供模板预览、规则模拟和正式重放共用；记录不存在返回 None，存储异常透传。
    """
    row = db.execute('SELECT source_id, envelope FROM events WHERE trace_id=?', (trace_id,)).fetchone()
    return _envelope(row) if row else None


def process_pending(store: Store) -> None:
    """在 store 中结算待处理事件；无返回值，事务失败透传且保留待处理状态。"""
    # 处理器使用路由模块；历史读取不依赖路由或模板，避免反向导入时形成环。
    from . import rules

    with store.transaction() as db:
        config = store.read_config()
        protocols = {channel['id']: channel.get('protocol') or {}
                     for channel in config['channels'] if channel['type'] == 'webhook'}
        rows = db.execute("SELECT * FROM events WHERE status='pending'").fetchall()
        active_closures = notification_controls.closed_scopes(db)
        for row in rows:
            envelope = _envelope(row)
            closed = {tuple(scope) for scope in json.loads(row['closed_scopes'])}
            closed.update(active_closures)
            kind = row['control_event_type'] or envelope['type']
            # 原始类型用于匹配控制范围；出站协议模板只读入站时已脱敏的信封。
            event = envelope | {'type': kind}

            def is_closed(channel_id, rule_id):
                """判断规则或渠道是否关闭；空渠道仅检查更宽范围。"""
                return notification_controls.matches_closed(closed, source_id=row['source_id'],
                    event_type=kind, channel_id=channel_id, rule_id=rule_id)

            plan = rules.evaluate(event, config, is_closed=is_closed)
            processed_at = datetime.now(UTC).isoformat()
            outcome = plan['status']
            if outcome == 'unmatched' and any(r['rule_id'] == 'push_rule' and event['type'] == 'gitea.push'
                                              for r in plan['results']):
                outcome = 'filtered'
            elif outcome == 'matched' and not plan['tasks']:
                if any(r.get('render_failed') for r in plan['results']):
                    outcome = 'failed'
                elif any(r['status'] == 'closed' for r in plan['results']):
                    outcome = 'closed'
                else:
                    outcome = 'channel_unavailable'
            # 事件结算与整批任务入库不可拆分，否则两者之间强停会漏发或重复建任务。
            for task in plan['tasks']:
                deliveries.enqueue(db, row['trace_id'], task['channel_id'], task['address'],
                                   task['message'], subject=task['subject'], channel_type=task['channel_type'],
                                   source_id=row['source_id'], event_type=kind, rule_id=task['rule_id'],
                                   protocol=protocols.get(task['channel_id']), event=envelope,
                                   target_kind=task.get('target_kind'), target_id=task.get('target_id'))
            db.execute('''UPDATE events SET status=?, reason=?, rule_results=?, processed_at=?, outcome=?
                          WHERE trace_id=?''', (plan['status'], plan['reason'],
                       json.dumps(redact(plan['results'], store.sensitive_fields)), processed_at, outcome, row['trace_id']))
