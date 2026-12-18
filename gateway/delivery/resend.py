"""管理人工补发：只重新排队最终失败的原投递任务，并原子记录操作结果。"""

from typing import Annotated

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from gateway.policy.notification_controls import delivery_mode

admin = APIRouter()
_Identifier = Annotated[str, Field(pattern='^[0-9a-f]{32}$')]


class _EventScope(BaseModel, extra='forbid'):
    trace_id: _Identifier


class _Selection(BaseModel, extra='forbid'):
    # 管理页最多展示最近 100 条记录；事件范围不受此上限约束。
    delivery_ids: list[_Identifier] = Field(min_length=1, max_length=100)


def blocked_reason(status: str, next_retry_at: str | None, recovery_status: str | None,
                   control_mode: str = 'open', *, channel_type: str | None = None,
                   channel_exists: bool = True) -> str | None:
    """返回任务不可补发的原因，包含原渠道缺失；可补发时返回 None，不抛异常。"""
    if status == 'recovery_hold' and not channel_exists:
        return 'channel_missing'
    if channel_type == 'nwt' and (status in ('partial', 'unknown')
                                  or status == 'recovery_hold' and recovery_status in ('sending', 'unknown')):
        return 'nwt_receipt_check'
    if status in ('canceled', 'cancelled'):
        return 'cancelled'
    if status in ('unknown', 'temporary', 'connection_error') and next_retry_at:
        return 'retry_scheduled'
    if status in ('failed', 'permanent', 'unknown', 'temporary', 'connection_error') and not next_retry_at:
        # 恢复确认不授权普通补发，后者会让失败任务重新入队。
        if recovery_status:
            return 'recovery_confirmed'
        if control_mode == 'closed':
            return 'notification_closed'
        return None if channel_exists else 'channel_missing'
    return status


@admin.post('/deliveries/resend')
def _resend(request: Request, scope: _Selection | _EventScope):
    store = request.app.state.store
    queued = []
    skipped = []
    with store.transaction() as db:
        channel_ids = {item['id'] for item in store.read_config()['channels']}
        if isinstance(scope, _EventScope):
            rows = db.execute('''SELECT d.delivery_id, d.status, d.next_retry_at, d.recovery_status,
                                        d.channel_type, d.channel_id FROM notifications n
                                 JOIN deliveries d ON d.notification_id=n.notification_id
                                 WHERE n.trace_id=? ORDER BY d.rowid''', (scope.trace_id,)).fetchall()
            candidates = {row['delivery_id']: row for row in rows}
            audit_scope = {'trace_id': scope.trace_id}
        else:
            candidates = {delivery_id: db.execute(
                '''SELECT status, next_retry_at, recovery_status, channel_type, channel_id
                   FROM deliveries WHERE delivery_id=?''', (delivery_id,)).fetchone()
                for delivery_id in dict.fromkeys(scope.delivery_ids)}
            audit_scope = {'delivery_ids': list(candidates)}
        for delivery_id, row in candidates.items():
            reason = blocked_reason(row['status'], row['next_retry_at'], row['recovery_status'],
                                    delivery_mode(db, delivery_id), channel_type=row['channel_type'],
                                    channel_exists=row['channel_id'] in channel_ids) if row else 'missing'
            if reason is not None:
                skipped.append({'delivery_id': delivery_id, 'reason': reason})
                continue
            # 检查与排队共享写事务，避免在任务进入待发送或发送中时重复补发。
            db.execute('''UPDATE deliveries SET status='pending', next_retry_at=NULL, suppress_retry=0,
                          retry_after_attempt_id=COALESCE((SELECT MAX(id) FROM attempts WHERE delivery_id=?), 0)
                          WHERE delivery_id=?''', (delivery_id, delivery_id))
            queued.append(delivery_id)
        result = {'queued': queued, 'skipped': skipped}
        store.audit(db, request.state.actor, 'delivery.resend', bool(queued), details={'scope': audit_scope, **result})
    if queued:
        request.app.state.wake.set()
    return result
