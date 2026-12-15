"""保存统一事件、脱敏原始报文和历史处理结果。"""

import json
import sqlite3
from datetime import UTC, datetime
from hashlib import sha256
from uuid import uuid4

from gateway.delivery import deliveries
from gateway.policy import notification_controls
from gateway.records.logs import redact
from gateway.runtime.store import Store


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


def load_envelope(db: sqlite3.Connection, trace_id: str, sensitive_fields: list[str]) -> dict | None:
    """从调用方事务按 trace_id 读取事件，并按当前 sensitive_fields 再次脱敏。

    供模板预览、规则模拟和正式重放共用；记录不存在返回 None，存储异常透传。
    """
    row = db.execute('SELECT source_id, envelope FROM events WHERE trace_id=?', (trace_id,)).fetchone()
    if row is None:
        return None
    # 可信来源身份仍用于路由；展示层另按当前字段遮蔽。
    event = _envelope(row)
    return redact(event, sensitive_fields) | {'source_id': row['source_id']}


def plan_deliveries(db: sqlite3.Connection, event: dict, config: dict, kind: str,
                    received_closed: tuple | list = ()) -> dict:
    """在 db 当前快照中按 config 与关闭范围求值；kind 是可信事件类型，received_closed 是接收时的关闭范围。返回计划，校验或读取异常透传。"""
    from gateway.policy import rules

    closed = {tuple(scope) for scope in received_closed}
    closed.update(notification_controls.closed_scopes(db))

    def is_closed(channel_id, rule_id):
        return notification_controls.matches_closed(closed, source_id=event['source_id'],
            event_type=kind, channel_id=channel_id, rule_id=rule_id)

    plan = rules.evaluate(event | {'type': kind}, config, is_closed=is_closed)
    plan['body_event'] = redact(event, config.get('sensitive_fields', []))
    webhook_ids = {task['channel_id'] for task in plan['tasks'] if task['channel_type'] == 'webhook'}
    # 只锁定正文参数；连接参数和凭据仍由每次发送读取当前配置。
    plan['body_settings'] = {
        channel['id']: {key: value for key, value in (channel.get('protocol') or {}).items()
                        if key in ('body_format', 'body_template')}
        for channel in config['channels'] if channel['id'] in webhook_ids
    }
    return plan


def enqueue_plan(db: sqlite3.Connection, trace_id: str, event: dict, kind: str, plan: dict) -> list[str]:
    """在 db 写事务中为 trace_id 入队 plan，用计划中的脱敏事件渲染正文、用 event 的可信实例与 kind 匹配控制范围；返回投递标识，写入失败透传。"""
    notification_ids = {}
    delivery_ids = []
    for task in plan['tasks']:
        person_id, target_id = task.get('person_id'), task.get('target_id')
        target = person_id or target_id or task['address']
        # 同一规则对同一业务目标只生成一条通知；地址和渠道专属内容仍逐任务固定。
        target_kind = 'person' if person_id else task.get('target_kind', 'address')
        key = (task['rule_id'], target_kind, target)
        if key not in notification_ids:
            notification_ids[key] = deliveries.create_notification(db, trace_id, target)
        delivery_ids.append(deliveries.enqueue(
            db, notification_ids[key], task['channel_id'], task['address'], task['message'],
            subject=task['subject'], channel_type=task['channel_type'],
            source_id=event['source_id'], event_type=kind, rule_id=task['rule_id'],
            protocol=plan['body_settings'].get(task['channel_id']), event=plan['body_event'],
            target_kind=task.get('target_kind'), target_id=target_id,
        ))
    return delivery_ids


def process_pending(store: Store, *, stopping) -> tuple[bool, bool]:
    """扫描待结算事件，stopping 表示应中止本轮；返回是否有进展及结算失败，扫描错误透传。"""
    with store.transaction(write=False) as db:
        traces = [row['trace_id'] for row in db.execute("SELECT trace_id FROM events WHERE status='pending' ORDER BY rowid")]
    progressed = failed = False
    for trace_id in traces:
        if stopping():
            break
        try:
            # 一条事件与自己的整批任务要原子提交，不能因下一条事件失败而回滚。
            with store.transaction() as db:
                row = db.execute("SELECT * FROM events WHERE trace_id=? AND status='pending'", (trace_id,)).fetchone()
                if row is None:
                    continue
                _process_event(db, store, row)
        except Exception:
            failed = True
        else:
            progressed = True
    return progressed, failed


def _process_event(db, store, row):
    config = store.read_config()
    envelope = _envelope(row)
    kind = row['control_event_type'] or envelope['type']
    plan = plan_deliveries(db, envelope, config, kind, json.loads(row['closed_scopes']))
    processed_at = datetime.now(UTC).isoformat()
    outcome = plan['status']
    if outcome == 'unmatched' and any(r['rule_id'] == 'push_rule' and kind == 'gitea.push'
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
    enqueue_plan(db, row['trace_id'], envelope, kind, plan)
    db.execute('''UPDATE events SET status=?, reason=?, rule_results=?, processed_at=?, outcome=?
                  WHERE trace_id=?''', (plan['status'], plan['reason'],
               json.dumps(redact(plan['results'], store.sensitive_fields)), processed_at, outcome, row['trace_id']))
