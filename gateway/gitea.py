"""Gitea 28.1.0 原生 JSON Webhook：验签并转换为网关事件，不参与存储和路由。"""

import hashlib
import hmac
import json
from collections.abc import Mapping

from fastapi import HTTPException
from pydantic import BaseModel, Field


# 只保留已知业务字段，避免把来源附带的凭据、未知嵌套对象写入事件记录。
class _Repository(BaseModel):
    id: int = Field(strict=True, gt=0)
    full_name: str = Field(pattern=r'\S')
    default_branch: str | None = None


class _Sender(BaseModel):
    login: str = Field(pattern=r'\S')


class _Commit(BaseModel):
    timestamp: str | None = None
    message: str | None = None


class _Push(BaseModel):
    repository: _Repository
    sender: _Sender
    ref: str = Field(pattern=r'^refs/(heads|tags)/\S+$')
    # Git 对象 ID 可能为 SHA-1 或 SHA-256；全零值表示引用的一端不存在。
    before: str = Field(pattern=r'^[0-9a-f]{40}([0-9a-f]{24})?$')
    after: str = Field(pattern=r'^[0-9a-f]{40}([0-9a-f]{24})?$')
    head_commit: _Commit | None = None
    commits: list[_Commit] | None = None


def parse(headers: Mapping[str, str], body: bytes, secret: str) -> dict:
    """按实例 secret 验证原始 body 和协议头，返回业务事件；认证或解析失败抛出 HTTPException。"""
    expected = hmac.digest(secret.encode(), body, 'sha256').hex()
    signature = headers.get('x-gitea-signature', '')
    if not secret or not signature.isascii() or not hmac.compare_digest(expected, signature):
        raise HTTPException(401, '验签失败')
    if headers.get('content-type', '').partition(';')[0].strip().lower() != 'application/json':
        raise HTTPException(415, '请使用 application/json')
    if headers.get('x-gitea-event-type') != 'push':
        raise HTTPException(422, '不支持此 Gitea 事件类型')
    try:
        push = _Push(**json.loads(body))
    except (ValueError, TypeError, RecursionError):
        raise HTTPException(422, 'Push 报文格式错误') from None

    # 原生 Push 没有独立变化 ID；历史重投会换投递 UUID。只能标识 ref 迁移，
    # 回退后再次发生完全相同的迁移与历史重投无法可靠区分。
    identity = json.dumps([push.repository.id, push.ref, push.before, push.after]).encode()
    return {
        'event_id': 'push:' + hashlib.sha256(identity).hexdigest(),
        'type': 'gitea.push', 'actor': push.sender.login,
        'repository': push.repository.full_name,
        'branch': push.ref.removeprefix('refs/heads/') if push.ref.startswith('refs/heads/') else None,
        # 提交时间可能早于推送数天，不能把它或接收时间冒充推送时间。
        'occurred_at': None,
        'data': push.model_dump(),
    }
