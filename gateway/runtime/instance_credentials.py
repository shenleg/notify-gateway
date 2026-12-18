"""按实例归属移除本地验签或投递凭据；不触碰管理会话及历史记录。"""

import sqlite3
from typing import Literal


def revoke(db: sqlite3.Connection, kind: Literal['source', 'channel'], instance_id: str) -> None:
    """在当前写事务中移除实例的全部凭据；数据库错误透传。"""
    if kind == 'source':
        db.execute('DELETE FROM auth.source_secrets WHERE source_id=?', (instance_id,))
    else:
        # YAML 可以更换同一 ID 的协议，旧协议下残留的凭据也不能继续保留。
        db.execute('DELETE FROM auth.channel_tokens WHERE channel_id=?', (instance_id,))
        db.execute('DELETE FROM auth.smtp_credentials WHERE channel_id=?', (instance_id,))
        db.execute('DELETE FROM auth.nwt_tokens WHERE channel_id=?', (instance_id,))
    db.execute('DELETE FROM auth.adapter_settings WHERE kind=? AND instance_id=?', (kind, instance_id))
