"""持久化通知、投递任务和投递尝试；任务快照不包含凭据。"""

import sqlite3
from datetime import UTC, datetime
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .delivery_result import SendResult
from .store import Store

admin = APIRouter()


def initialize(db: sqlite3.Connection) -> None:
    """在启动事务 db 中建立队列表及查询索引；无返回值，数据库错误透传。"""
    db.execute('''CREATE TABLE IF NOT EXISTS notifications (
        notification_id TEXT PRIMARY KEY, trace_id TEXT NOT NULL, target TEXT NOT NULL)''')
    db.execute('CREATE INDEX IF NOT EXISTS trace_notifications ON notifications(trace_id)')
    db.execute('''CREATE TABLE IF NOT EXISTS deliveries (
        delivery_id TEXT PRIMARY KEY, notification_id TEXT NOT NULL, channel_id TEXT NOT NULL,
        address TEXT NOT NULL, message TEXT NOT NULL, created_at TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending')''')
    db.execute('CREATE INDEX IF NOT EXISTS notification_tasks ON deliveries(notification_id)')
    db.execute("CREATE INDEX IF NOT EXISTS ready_tasks ON deliveries(status) WHERE status='pending'")
    db.execute('''CREATE TABLE IF NOT EXISTS attempts (
        id INTEGER PRIMARY KEY, delivery_id TEXT NOT NULL, started_at TEXT NOT NULL,
        finished_at TEXT, status TEXT NOT NULL, detail TEXT, http_status INTEGER)''')
    db.execute('CREATE INDEX IF NOT EXISTS task_attempts ON attempts(delivery_id)')
    # 单进程启动时已无活跃请求；不能把上次未记下结果的尝试当成未发送或已成功。
    interrupted = db.execute("SELECT delivery_id FROM deliveries WHERE status='sending'").fetchall()
    for row in interrupted:
        finish(db, row['delivery_id'], SendResult('unknown', '上次发送中断，未能确认结果'))


def enqueue(db: sqlite3.Connection, trace_id: str, channel_id: str, address: str, message: str) -> None:
    """在事件结算事务 db 内为 trace_id 创建通知，固定实例、地址和正文；无返回值，写入错误透传。"""
    notification_id = uuid4().hex
    db.execute('INSERT INTO notifications(notification_id,trace_id,target) VALUES (?,?,?)',
               (notification_id, trace_id, address))
    db.execute('''INSERT INTO deliveries(delivery_id,notification_id,channel_id,address,message,created_at)
                  VALUES (?,?,?,?,?,?)''',
               (uuid4().hex, notification_id, channel_id, address, message, datetime.now(UTC).isoformat()))


def claim(db: sqlite3.Connection) -> dict | None:
    """在写事务 db 内领取最早待发任务并登记尝试，返回单次发送参数或空；存储错误透传。"""
    task = db.execute("""SELECT delivery_id, notification_id, channel_id, address, message
                         FROM deliveries WHERE status='pending' ORDER BY rowid LIMIT 1""").fetchone()
    if not task:
        return None
    db.execute("UPDATE deliveries SET status='sending' WHERE delivery_id=?", (task['delivery_id'],))
    db.execute("INSERT INTO attempts(delivery_id, started_at, status) VALUES (?, ?, 'sending')",
               (task['delivery_id'], datetime.now(UTC).isoformat()))
    return dict(task)


def finish(db: sqlite3.Connection, delivery_id: str, result: SendResult) -> None:
    """将 delivery_id 的本次结果 result 与任务状态在 db 一起提交；无返回值，存储错误透传。"""
    db.execute('''UPDATE attempts SET finished_at=?, status=?, detail=?, http_status=?
                  WHERE delivery_id=? AND status='sending' ''',
               (datetime.now(UTC).isoformat(), result.status, result.detail, result.http_status, delivery_id))
    db.execute('UPDATE deliveries SET status=? WHERE delivery_id=?', (result.status, delivery_id))


@admin.get('/deliveries')
def _list(request: Request, trace_id: str | None = None):
    with request.app.state.store.transaction(write=False) as db:
        query = '''SELECT n.trace_id, n.target, d.* FROM deliveries d
                   JOIN notifications n ON n.notification_id=d.notification_id'''
        # 最近记录与事件首屏同为 100 条，按追踪 ID 查看时不能截断这次事件的任务。
        if trace_id is None:
            rows = db.execute(query + ' ORDER BY d.rowid DESC LIMIT 100')
        else:
            rows = db.execute(query + ' WHERE n.trace_id=? ORDER BY d.rowid', (trace_id,))
        records = []
        for row in rows:
            attempts = db.execute('SELECT * FROM attempts WHERE delivery_id=? ORDER BY id',
                                  (row['delivery_id'],))
            records.append(dict(row) | {'attempts': [dict(item) for item in attempts]})
        return records


class _RecoveryChoice(BaseModel, extra='forbid'):
    confirm: bool = Field(strict=True)


@admin.post('/deliveries/{delivery_id}/recovery-retry', status_code=202)
def _recovery_retry(request: Request, delivery_id: str, choice: _RecoveryChoice):
    if not choice.confirm:
        raise HTTPException(422, '请核对接收端记录并明确确认再次尝试')
    with request.app.state.store.transaction() as db:
        # 按投递标识原子领取确认，避免重复点击或并发请求多次入队。
        selected = db.execute("""UPDATE deliveries SET status='pending'
                                 WHERE delivery_id=? AND status='recovery_hold'""", (delivery_id,))
        if not selected.rowcount:
            raise HTTPException(409, '只能再次尝试恢复后待核对的投递任务')
        Store.audit(db, request.state.actor, 'restore.retry')
    request.app.state.wake.set()
    return {'delivery_id': delivery_id}
