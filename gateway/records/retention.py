"""按有效配置自动清理过期历史，不拆散投递的恢复数据。"""

import sqlite3
from datetime import UTC, datetime, timedelta
from threading import Event
from time import monotonic

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from gateway.processing import events
from gateway.runtime.store import Store
from . import logs

admin = APIRouter()


class RetentionSettings(BaseModel, extra='forbid'):
    """以 retention_days 指定留存天数；默认 30 天，非法值抛出 ValidationError。"""

    # 上限为约一百年，避免误填超长期限或计算截止时间溢出。
    retention_days: int = Field(default=30, strict=True, ge=1, le=36500)


def validate_config(value: int) -> None:
    """校验 YAML 中的留存天数 value；成功不返回值，非法值抛出 ValidationError。"""
    RetentionSettings(retention_days=value)


@admin.get('/logs/retention')
def _settings(request: Request):
    return _policy(request.app.state.store.read_config())


def _policy(config: dict) -> RetentionSettings:
    return RetentionSettings(retention_days=config.get('retention_days', 30))


@admin.put('/logs/retention')
def _save_settings(request: Request, settings: RetentionSettings):
    store = request.app.state.store
    with store.transaction() as db:
        config = store.read_config()
        config.update(settings.model_dump())
        store.audit(db, request.state.actor, 'retention.update')
        store.write_config(config)
    return settings


def _prune(db: sqlite3.Connection, cutoff: str) -> tuple[int, ...]:
    # 一条追踪时间线整体留存；只允许已知终态到期，未来的暂停/恢复状态默认受保护。
    # 最近结算的旧任务仍可查；尝试记录也参与判断，避免旧任务刚恢复成功就消失。
    db.execute('CREATE TEMP TABLE expired_traces (trace_id TEXT PRIMARY KEY)')
    expired = db.execute('''INSERT INTO expired_traces
        SELECT e.trace_id FROM events e
        WHERE e.received_at < ? AND e.status IN ('matched', 'unmatched', 'filtered')
          AND NOT EXISTS (
              SELECT 1 FROM notifications n JOIN deliveries d USING (notification_id)
              WHERE n.trace_id=e.trace_id AND (
                  (d.status NOT IN ('success', 'failed', 'permanent', 'cancelled', 'transport_acknowledged', 'partial')
                   AND NOT (d.channel_type='nwt' AND d.status='unknown' AND d.next_retry_at IS NULL))
                  OR d.next_retry_at IS NOT NULL OR d.created_at >= ?
                  OR EXISTS (SELECT 1 FROM attempts a WHERE a.delivery_id=d.delivery_id
                             AND (a.finished_at IS NULL OR a.finished_at >= ? OR a.started_at >= ?))
              )
          )''', (cutoff,) * 4).rowcount
    if expired:
        events.preserve_receipts(db)
        db.execute('DELETE FROM event_replays WHERE trace_id IN (SELECT trace_id FROM expired_traces)')
    # 选集与所有删除在同一写事务内，避免认领或补发夹在判断与删除之间。
    deliveries = '''SELECT d.delivery_id FROM deliveries d JOIN notifications n USING (notification_id)
                    WHERE n.trace_id IN (SELECT trace_id FROM expired_traces)'''
    counts = tuple(db.execute(statement).rowcount for statement in (
        f'DELETE FROM attempts WHERE delivery_id IN ({deliveries})',
        f'DELETE FROM deliveries WHERE delivery_id IN ({deliveries})',
        'DELETE FROM notifications WHERE trace_id IN (SELECT trace_id FROM expired_traces)',
        'DELETE FROM events WHERE trace_id IN (SELECT trace_id FROM expired_traces)',
    ))
    return counts + tuple(db.execute(statement, (cutoff,)).rowcount for statement in (
        'DELETE FROM audit WHERE time < ?', 'DELETE FROM channel_tests WHERE time < ?',
    ))


def run(store: Store, stop: Event) -> None:
    """为 store 启动、定时及留存期限变更时执行维护，直到 stop；存储故障记录后再试，无返回值。"""
    previous_days = None
    next_sweep = 0.0
    # 定期检查有效配置（含宿主机修改），无需管理员访问；常规清理每小时运行以减少写锁竞争。
    while not stop.is_set():
        try:
            with store.transaction(write=False):
                days = _policy(store.read_config()).retention_days
            if days != previous_days or monotonic() >= next_sweep:
                with store.transaction() as db:
                    # 取得写锁后重读，避免使用读写事务之间已被延长的期限。
                    days = _policy(store.read_config()).retention_days
                    cutoff = (datetime.now(UTC) - timedelta(days=days)).isoformat()
                    counts = _prune(db, cutoff)
                logs.prune_history(store.home, cutoff, counts)
                previous_days, next_sweep = days, monotonic() + 3600
        except sqlite3.Error:
            logs.report_retention_error(store.home)
        stop.wait(5)
