"""接收事件源和投递渠道的管理员删除请求，返回可操作的阻断原因。"""

from fastapi import APIRouter, HTTPException, Request

from gateway.policy.instance_removal import RemovalBlocked, remove_instance

admin = APIRouter()


@admin.delete('/sources/{source_id}')
def _delete_source(request: Request, source_id: str):
    return _delete(request, 'source', source_id)


@admin.delete('/channels/{channel_id}')
def _delete_channel(request: Request, channel_id: str):
    return _delete(request, 'channel', channel_id)


def _delete(request, kind, instance_id):
    try:
        removed = remove_instance(request.app.state.store, kind, instance_id, request.state.actor)
    except RemovalBlocked as exc:
        raise HTTPException(409, str(exc)) from None
    if not removed:
        raise HTTPException(404, '找不到该实例，请刷新列表')
    return {'id': instance_id}
