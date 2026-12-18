"""持久化通知、投递任务和投递尝试；任务快照不包含凭据。"""

import json
import sqlite3
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from gateway.policy.notification_controls import control_predicate, delivery_mode
from gateway.records.record_query import DEFAULT_PAGE_SIZE, list_response
from gateway.records.trace import query_records
from gateway.runtime.store import Store
from . import nwt, webhook
from .delivery_result import SendResult

admin = APIRouter()
_RETRYABLE = ('temporary', 'unknown', 'connection_error')


class RetryPolicy(BaseModel, extra='forbid'):
    """按次配置距上次结束的等待秒数，空列表禁用自动重试；非法值抛出 ValidationError。"""

    # 单次最多等待一天，限制重试次数，避免误填导致长期积压或无限重复请求。
    intervals_seconds: list[Annotated[int, Field(strict=True, gt=0, le=86400)]] = Field(max_length=32)


def retry_policy(config: dict) -> RetryPolicy:
    """读取有效 config 中的策略，未配置时按首期规格重试五次；非法值抛出 ValidationError。"""
    return RetryPolicy(**config.get('retry_policy', {'intervals_seconds': [10, 30, 60, 300, 900]}))


@admin.get('/retry-policy')
def _policy(request: Request):
    return retry_policy(request.app.state.store.read_config())


@admin.put('/retry-policy')
def _save_policy(request: Request, policy: RetryPolicy):
    store = request.app.state.store
    with store.transaction() as db:
        config = store.read_config()
        config['retry_policy'] = policy.model_dump()
        store.audit(db, request.state.actor, 'retry.update')
        store.write_config(config)
    return policy


def initialize(db: sqlite3.Connection, store: Store) -> None:
    """在启动事务 db 中建立队列表并按 store 策略恢复中断；无返回值，数据库错误透传。"""
    db.execute('''CREATE TABLE IF NOT EXISTS notifications (
        notification_id TEXT PRIMARY KEY, trace_id TEXT NOT NULL, target TEXT NOT NULL)''')
    db.execute('CREATE INDEX IF NOT EXISTS trace_notifications ON notifications(trace_id)')
    db.execute('''CREATE TABLE IF NOT EXISTS deliveries (
        delivery_id TEXT PRIMARY KEY, notification_id TEXT NOT NULL, channel_id TEXT NOT NULL,
        channel_type TEXT NOT NULL DEFAULT 'webhook',
        address TEXT NOT NULL, message TEXT NOT NULL, subject TEXT, rule_id TEXT, created_at TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending')''')
    columns = {row['name'] for row in db.execute('PRAGMA table_info(deliveries)')}
    if 'channel_type' not in columns:
        # 集成基线只会创建正式出站 Webhook 任务，不从可能已变更的实例反推旧任务类型。
        db.execute("ALTER TABLE deliveries ADD COLUMN channel_type TEXT NOT NULL DEFAULT 'webhook'")
    if 'rule_id' not in columns:
        db.execute('ALTER TABLE deliveries ADD COLUMN rule_id TEXT')
    if 'subject' not in columns:
        # 历史通知没有独立主题；不能用当前模板为旧任务补写内容。
        db.execute('ALTER TABLE deliveries ADD COLUMN subject TEXT')
    # 旧版已结算的异常没有约定重试时间，升级时不能无条件重发。
    if 'next_retry_at' not in columns:
        db.execute('ALTER TABLE deliveries ADD COLUMN next_retry_at TEXT')
    if 'body' not in columns:
        db.execute('ALTER TABLE deliveries ADD COLUMN body BLOB')
        db.execute('ALTER TABLE deliveries ADD COLUMN body_format TEXT')
    if 'target_kind' not in columns:
        db.execute('ALTER TABLE deliveries ADD COLUMN target_kind TEXT')
        db.execute('ALTER TABLE deliveries ADD COLUMN target_id TEXT')
    if 'recovery_status' not in columns:
        db.execute('ALTER TABLE deliveries ADD COLUMN recovery_status TEXT')
    for name, kind in {'source_id': 'TEXT', 'event_type': 'TEXT',
                       'cancellation_reason': 'TEXT', 'suppress_retry': 'INTEGER NOT NULL DEFAULT 0'}.items():
        if name not in columns:
            db.execute(f'ALTER TABLE deliveries ADD COLUMN {name} {kind}')
    if 'source_id' not in columns:
        # 不能按当前配置猜测历史任务的规则归属；来源和类型仍能从事件恢复。
        db.execute("""UPDATE deliveries AS d SET (source_id,event_type)=(
            SELECT e.source_id,json_extract(e.envelope,'$.type') FROM notifications n
            JOIN events e ON e.trace_id=n.trace_id WHERE n.notification_id=d.notification_id)""")
    if 'retry_after_attempt_id' not in columns:
        db.execute('ALTER TABLE deliveries ADD COLUMN retry_after_attempt_id INTEGER NOT NULL DEFAULT 0')
    db.execute('CREATE INDEX IF NOT EXISTS due_tasks ON deliveries(next_retry_at) WHERE next_retry_at IS NOT NULL')
    db.execute('CREATE INDEX IF NOT EXISTS notification_tasks ON deliveries(notification_id)')
    db.execute("CREATE INDEX IF NOT EXISTS ready_tasks ON deliveries(status) WHERE status='pending'")
    db.execute('''CREATE TABLE IF NOT EXISTS attempts (
        id INTEGER PRIMARY KEY, delivery_id TEXT NOT NULL, started_at TEXT NOT NULL,
        finished_at TEXT, status TEXT NOT NULL, detail TEXT, http_status INTEGER)''')
    if 'nwt_result' not in {row['name'] for row in db.execute('PRAGMA table_info(attempts)')}:
        db.execute('ALTER TABLE attempts ADD COLUMN nwt_result TEXT')
    db.execute('CREATE INDEX IF NOT EXISTS task_attempts ON attempts(delivery_id)')
    # 单进程启动时已无活跃请求；不能把上次未记下结果的尝试当成未发送或已成功。
    interrupted = db.execute("SELECT delivery_id, channel_type FROM deliveries WHERE status='sending'").fetchall()
    for row in interrupted:
        result_type = nwt.SendResult if row['channel_type'] == 'nwt' else SendResult
        finish(db, row['delivery_id'], result_type('unknown', '上次发送中断，未能确认结果'), store)


def create_notification(db: sqlite3.Connection, trace_id: str, target: str) -> str:
    """在 db 为 trace_id 下的 target 登记一条通知并返回标识；存储错误透传。"""
    notification_id = uuid4().hex
    db.execute('INSERT INTO notifications(notification_id,trace_id,target) VALUES (?,?,?)',
               (notification_id, trace_id, target))
    return notification_id


def enqueue(db: sqlite3.Connection, notification_id: str, channel_id: str, address: str, message: str,
            subject: str | None = None, *, source_id: str, event_type: str, rule_id: str,
            channel_type: str, protocol: dict | None = None, event: dict | None = None,
            target_kind: nwt.TargetKind | None = None, target_id: str | None = None) -> str:
    """在 db 为 notification_id 固定投递渠道、地址、内容、策略归属及可选内网通目标或 Webhook 正文；返回新投递标识，写入失败透传。"""
    delivery_id = uuid4().hex
    body = body_format = None
    if protocol is not None:
        settings = webhook.Protocol.model_validate(protocol)
        body_format = settings.body_format
        try:
            body = webhook.render_body(settings, message=message, notification_id=notification_id,
                                       delivery_id=delivery_id, event=event)
        except (ValueError, RecursionError):
            # 保留任务以便追踪固定原因；缺字段不触发 HTTP，亦不回滚其他任务。
            pass
    db.execute('''INSERT INTO deliveries
                  (delivery_id,notification_id,channel_id,channel_type,address,message,subject,created_at,
                   source_id,event_type,rule_id,body,body_format,target_kind,target_id)
                  VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
               (delivery_id, notification_id, channel_id, channel_type, address, message, subject,
                datetime.now(UTC).isoformat(), source_id, event_type, rule_id, body, body_format, target_kind, target_id))
    return delivery_id


def claim(db: sqlite3.Connection) -> tuple[dict | None, float | None]:
    """在 db 写事务内登记一次尝试，返回发送参数或空闲等待秒数（空表示无期限）；存储错误透传。"""
    now = datetime.now(UTC)
    blocked = control_predicate()
    retry = db.execute(f"""SELECT delivery_id, next_retry_at FROM deliveries d
                          WHERE next_retry_at IS NOT NULL AND status IN (?,?,?) AND NOT {blocked}
                          ORDER BY next_retry_at LIMIT 1""", _RETRYABLE).fetchone()
    delay = (datetime.fromisoformat(retry['next_retry_at']) - now).total_seconds() if retry else None
    # 分开查最近的重试和首发，避免扫描历史任务；到期重试不能被持续入队的新消息饿死。
    if delay is not None and delay <= 0:
        delivery_id = retry['delivery_id']
    else:
        pending = db.execute(f"SELECT delivery_id FROM deliveries d WHERE status='pending' AND NOT {blocked} ORDER BY rowid LIMIT 1").fetchone()
        if not pending:
            return None, delay
        delivery_id = pending['delivery_id']
    task = db.execute("""UPDATE deliveries SET status='sending', next_retry_at=NULL WHERE delivery_id=?
                         RETURNING delivery_id, notification_id, channel_id, channel_type, address, message, subject, body, body_format, target_kind, target_id""",
                      (delivery_id,)).fetchone()
    db.execute("INSERT INTO attempts(delivery_id, started_at, status) VALUES (?, ?, 'sending')",
               (delivery_id, now.isoformat()))
    return dict(task), None


def finish(db: sqlite3.Connection, delivery_id: str, result: SendResult | nwt.SendResult, store: Store) -> None:
    """在 db 结算 delivery_id 的结果 result，按 store 有效策略安排下一次尝试；存储错误透传。"""
    now = datetime.now(UTC)
    native = isinstance(result, nwt.SendResult)
    facts = json.dumps(asdict(result)) if native else None
    db.execute('''UPDATE attempts SET finished_at=?, status=?, detail=?, http_status=?, nwt_result=?
                  WHERE delivery_id=? AND status='sending' ''',
               (now.isoformat(), result.status, result.detail, result.http_status, facts, delivery_id))
    due = None
    status = result.status
    if native and status == 'rejected':
        status = 'permanent' if result.submission == 'none' else 'unknown'
    # 原生发送没有请求幂等性；只有明确未提交的可恢复结果才允许再次 POST。
    retryable = (status in ('temporary', 'connection_error') and result.submission == 'none'
                 if native else status in _RETRYABLE)
    if retryable:
        # 恢复确认只授权一次请求，即使请求中断也不能用普通重启策略再次发出。
        recovered = db.execute('SELECT recovery_status,suppress_retry FROM deliveries WHERE delivery_id=?', (delivery_id,)).fetchone()
        if recovered['recovery_status'] is None and not recovered['suppress_retry']:
            intervals = retry_policy(store.read_config()).intervals_seconds
            # 补发开启新一轮调度，但旧尝试仍属于同一个投递任务。
            count = db.execute('''SELECT COUNT(*) FROM attempts WHERE delivery_id=? AND id >
                               (SELECT retry_after_attempt_id FROM deliveries WHERE delivery_id=?)''',
                               (delivery_id, delivery_id)).fetchone()[0]
            if count <= len(intervals):
                due = (now + timedelta(seconds=intervals[count - 1])).isoformat()
            else:
                # 耗尽只终结调度，不能把最后一次未知改写为明确拒绝。
                status = 'failed'
    db.execute('UPDATE deliveries SET status=?, next_retry_at=? WHERE delivery_id=?',
               (status, due, delivery_id))


@admin.get('/deliveries')
def _list(request: Request, trace_id: str | None = None):
    return list_response(request, partial(query_records, request.app.state.store, 'deliveries'),
                         legacy_limit=None if trace_id is not None else DEFAULT_PAGE_SIZE)


class _RecoveryChoice(BaseModel, extra='forbid'):
    confirm: bool = Field(strict=True)


@admin.post('/deliveries/{delivery_id}/recovery-retry', status_code=202)
def _recovery_retry(request: Request, delivery_id: str, choice: _RecoveryChoice):
    if not choice.confirm:
        raise HTTPException(422, '请核对接收端记录并明确确认再次尝试')
    with request.app.state.store.transaction() as db:
        if delivery_mode(db, delivery_id) == 'closed':
            raise HTTPException(409, '此投递任务的通知已关闭')
        task = db.execute("SELECT channel_id FROM deliveries WHERE delivery_id=? AND status='recovery_hold'",
                          (delivery_id,)).fetchone()
        if task and not any(item['id'] == task['channel_id'] for item in request.app.state.store.read_config()['channels']):
            raise HTTPException(409, '原投递渠道已不存在')
        # 按投递标识原子领取确认，避免重复点击或并发请求多次入队。
        selected = db.execute("""UPDATE deliveries SET status='pending'
                                 WHERE delivery_id=? AND status='recovery_hold'
                                 AND NOT (channel_type='nwt' AND recovery_status IN
                                          ('sending','unknown','partial','transport_acknowledged'))""", (delivery_id,))
        if not selected.rowcount:
            raise HTTPException(409, '只能再次尝试恢复后待核对的投递任务')
        Store.audit(db, request.state.actor, 'restore.retry')
    request.app.state.wake.set()
    return {'delivery_id': delivery_id}
