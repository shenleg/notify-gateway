"""为管理列表与导出提供共用业务查询，按追踪 ID 装配处理时间线。"""

import json
from collections.abc import Mapping

from fastapi import APIRouter, HTTPException, Request

from .logs import for_trace, redact
from .notification_controls import delivery_mode
from .resend import blocked_reason
from .store import Store

admin = APIRouter()
_EVENT = '''e.trace_id, e.source_id, e.event_id, e.received_at, e.envelope, e.status, e.reason, e.duplicates,
            e.source_type, e.rule_results, e.outcome, e.processed_at, e.duplicate_at'''
_TASK = '''SELECT n.trace_id, n.target, d.* FROM deliveries d
           JOIN notifications n ON n.notification_id=d.notification_id'''
_EVENT_FIELDS = {'trace_id': 'e.trace_id', 'source_type': 'e.source_type', 'source_id': 'e.source_id',
                 'event_status': 'e.status', 'event_outcome': 'COALESCE(e.outcome, e.status)',
                 **{key: f"json_extract(e.envelope, '$.{key}')" for key in ('type', 'repository', 'actor')}}
_TASK_FIELDS = {'channel_id': 'd.channel_id', 'target': 'n.target', 'delivery_status': 'd.status'}
_RECENT = 100  # 保留既有列表的首屏上限。


def _event(row):
    record = dict(row)
    results = record.pop('rule_results')
    return json.loads(record.pop('envelope')) | record | {'rule_results': json.loads(results) if results else []}


def _tasks(db, rows):
    records = []
    for row in rows:
        record = dict(row)
        # 协议正文快照只给发送器使用，不能跟随列表或时间线导出。
        record.pop('body')
        record.pop('body_format')
        record.pop('suppress_retry')
        record.pop('retry_after_attempt_id')
        mode = delivery_mode(db, row['delivery_id'])
        record['control_mode'] = mode
        record['resend_blocked_reason'] = blocked_reason(
            row['status'], row['next_retry_at'], row['recovery_status'], mode, channel_type=row['channel_type'])
        attempts = [dict(attempt) for attempt in db.execute(
            'SELECT * FROM attempts WHERE delivery_id=? ORDER BY id', (row['delivery_id'],))]
        for attempt in attempts:
            facts = attempt.pop('nwt_result')
            if facts is not None:
                attempt['nwt_result'] = json.loads(facts)
        record['attempts'] = attempts
        records.append(record)
    return records


def _where(fields, filters, sensitive_fields):
    clauses, values = [], []
    for key, expression in fields.items():
        if key not in filters:
            continue
        # 不能通过筛选探测已经被当前配置隐藏的值。
        field = {'event_status': 'status', 'delivery_status': 'status', 'event_outcome': 'outcome'}.get(key, key)
        if redact({field: None}, sensitive_fields)[field] == '***':
            expression = "'***'"
        clauses.append(expression + '=?')
        values.append(filters[key])
    return clauses, values


def query_records(store: Store, kind: str, filters: Mapping[str, str], *,
                  limit: int | None = _RECENT, offset: int = 0) -> list[dict]:
    """用 filters 精确组合筛选 store 中的 events 或 deliveries，返回脱敏记录。

    筛选先于分页；offset 跳过已读取的记录，limit=None 读取完整结果供导出。
    未知类别抛出 ValueError，存储失败透传。
    """
    with store.transaction(write=False) as db:
        event_where, event_params = _where(_EVENT_FIELDS, filters, store.sensitive_fields)
        task_where, task_params = _where(_TASK_FIELDS, filters, store.sensitive_fields)
        if 'rule_id' in filters:
            rule_match = "EXISTS (SELECT 1 FROM json_each(e.rule_results) r WHERE json_extract(r.value, '$.rule_id')=?)"
            if task_where or kind == 'deliveries':
                clauses, values = _where({'rule_id': 'd.rule_id'}, filters, store.sensitive_fields)
                task_where.extend(clauses)
                task_params.extend(values)
            else:
                if redact({'rule_id': None}, store.sensitive_fields)['rule_id'] == '***':
                    rule_match = "'***'=?"
                event_where.append(rule_match)
                event_params.append(filters['rule_id'])
        if kind == 'events':
            query = f'SELECT {_EVENT} FROM events e'
            if task_where:
                # 所有投递条件必须匹配同一任务；没有投递条件时保留无任务事件。
                event_where.append('EXISTS (' + _TASK + ' WHERE n.trace_id=e.trace_id AND '
                                   + ' AND '.join(task_where) + ')')
            order = 'e.rowid DESC'
        elif kind == 'deliveries':
            query = _TASK + ' JOIN events e ON e.trace_id=n.trace_id'
            event_where.extend(task_where)
            order = 'd.rowid' if 'trace_id' in filters else 'd.rowid DESC'
        else:
            raise ValueError('不支持的业务记录类别')
        if event_where:
            query += ' WHERE ' + ' AND '.join(event_where)
        rows = db.execute(query + f' ORDER BY {order} LIMIT ? OFFSET ?',
                          (*event_params, *task_params, -1 if limit is None else limit, offset))
        records = [_event(row) for row in rows] if kind == 'events' else _tasks(db, rows)
        return redact(records, store.sensitive_fields)


@admin.get('/events')
def _events(request: Request):
    return query_records(request.app.state.store, 'events', request.query_params)


@admin.get('/deliveries/{delivery_id}/timeline')
def _delivery_timeline(request: Request, delivery_id: str):
    return _timeline(request, delivery_id=delivery_id)


@admin.get('/events/{trace_id}/timeline')
def _event_timeline(request: Request, trace_id: str):
    return _timeline(request, trace_id=trace_id)


def _timeline(request, *, trace_id=None, delivery_id=None):
    store = request.app.state.store
    with store.transaction(write=False) as db:
        if delivery_id is not None:
            match = db.execute(_TASK + ' WHERE d.delivery_id=?', (delivery_id,)).fetchone()
            if match is None:
                raise HTTPException(404, '没有此投递任务')
            trace_id = match['trace_id']
        row = db.execute(f'SELECT {_EVENT}, raw_payload FROM events e WHERE e.trace_id=?', (trace_id,)).fetchone()
        if row is None:
            raise HTTPException(404, '没有此事件记录')
        event = _event(row)
        raw = event.pop('raw_payload')
        tasks = _tasks(db, db.execute(_TASK + ' WHERE n.trace_id=? ORDER BY d.rowid', (trace_id,)))
    rule = {'outcome': event['outcome'] or event['status'], 'reason': event['reason']}
    steps = [{'kind': 'received', 'time': event['received_at']}]
    if event['reason']:
        steps.append({'kind': 'rule', 'time': event['processed_at'], **rule})
    for item in event['rule_results']:
        steps.append({'kind': 'rule_result', 'time': event['processed_at'], **item})
    if event['duplicates']:
        steps.append({'kind': 'duplicate', 'time': event['duplicate_at'], 'count': event['duplicates']})
    for task in tasks:
        delivery_id = task['delivery_id']
        steps.append({'kind': 'delivery', 'time': task['created_at'], 'delivery_id': delivery_id})
        for number, attempt in enumerate(task['attempts'], 1):
            steps.append({'kind': 'attempt', 'time': attempt['started_at'], 'delivery_id': delivery_id,
                          'number': number, **attempt})
    steps.extend(for_trace(store.home, trace_id))
    steps.sort(key=lambda step: (step['time'] is None, step['time'] or ''))
    return redact({'event': event, 'parsed': json.loads(row['envelope']), 'raw': json.loads(raw) if raw else None,
                   'rule': rule, 'deliveries': tasks, 'steps': steps}, store.sensitive_fields)
