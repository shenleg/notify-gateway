"""按同一个 SQLite 快照统计正式事件、任务与渠道最近投递结果。"""

from datetime import UTC, datetime, timedelta, timezone

from fastapi import APIRouter, Request

admin = APIRouter()
# 内网后台统一按北京时间划日，避免容器的 UTC 和管理员电脑的本地日期不一致。
_BEIJING = timezone(timedelta(hours=8))


@admin.get('/overview')
def _overview(request: Request):
    state = request.app.state
    with state.store.transaction(write=False) as db:
        now = datetime.now(_BEIJING)
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        bounds = (midnight.astimezone(UTC).isoformat(), (midnight + timedelta(days=1)).astimezone(UTC).isoformat())
        events = db.execute('SELECT COUNT(*) FROM events WHERE received_at >= ? AND received_at < ?',
                            bounds).fetchone()[0]
        # 一项任务只计一次；已安排重试的失败尝试尚未结算，跨日积压仍需处理。
        counts = db.execute('''SELECT status, next_retry_at IS NOT NULL AS retrying, COUNT(*) AS total,
                               COUNT(*) FILTER (WHERE created_at >= ? AND created_at < ?) AS today
                               FROM deliveries GROUP BY status, retrying''', bounds).fetchall()
        succeeded = sum(row['today'] for row in counts if row['status'] == 'success')
        failed = sum(row['today'] for row in counts if not row['retrying'] and row['status'] in (
            'failed', 'permanent', 'temporary', 'connection_error'))
        completed = succeeded + failed
        backlog = sum(row['total'] for row in counts if row['status'] in ('pending', 'sending')
                      or (row['retrying'] and row['status'] in ('temporary', 'connection_error', 'unknown')))
        # 恢复后的待核对任务不能自动发送，不算入可继续处理的积压或成功率分母。
        held = sum(row['total'] for row in counts if row['status'] == 'recovery_hold')
        channels = [_channel_status(db, channel) for channel in state.store.read_config()['channels']]
        return {'time': now.isoformat(timespec='seconds'), 'events': events, 'succeeded': succeeded, 'failed': failed,
                'completed': completed, 'success_rate': round(100 * succeeded / completed, 1) if completed else None,
                'backlog': backlog, 'held': held, 'channels': channels,
                'processor': 'ok' if state.processor.is_alive() and state.planner.is_alive() else 'stopped'}


def _channel_status(db, channel):
    status, observed_at = 'disabled', None
    if channel['enabled']:
        # 用已结束的正式尝试而不是当前任务状态；排队、退避或中止不能伪装成健康。
        # Webhook 换址后旧任务仍使用固定地址，不能拿旧地址的结果给新地址背书。
        address_filter = ' AND d.address = ?' if channel['type'] == 'webhook' else ''
        args = (channel['id'], channel['url']) if address_filter else (channel['id'],)
        recent = db.execute('''SELECT a.status, a.finished_at FROM attempts a
                               JOIN deliveries d ON d.delivery_id = a.delivery_id
                               WHERE d.channel_id = ? AND a.finished_at IS NOT NULL''' + address_filter + '''
                               ORDER BY a.finished_at DESC, a.id DESC LIMIT 1''', args).fetchone()
        if recent:
            observed_at = recent['finished_at']
            status = {'success': 'ok', 'unknown': 'unknown', 'transport_acknowledged': 'unknown'}.get(recent['status'], 'error')
        else:
            status = 'unobserved'
    return {'id': channel['id'], 'name': channel['name'], 'status': status, 'observed_at': observed_at}
