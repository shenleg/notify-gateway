"""管理事件源验签凭据，从独立凭据库读取，不进入公开配置。"""

import sqlite3

from gateway.adapter_sdk import SourceManifest
from gateway.runtime import adapter_settings


def initialize(db: sqlite3.Connection) -> None:
    """在启动事务 db 中准备事件源凭据表；存储错误透传。"""
    adapter_settings.initialize(db)
    db.execute('''CREATE TABLE IF NOT EXISTS auth.source_secrets (
        source_id TEXT PRIMARY KEY, secret TEXT NOT NULL)''')


def read_gitea(db: sqlite3.Connection, source_id: str) -> str | None:
    """读取指定 Gitea 实例的密钥；尚未设置时返回 None，查询错误透传。"""
    row = db.execute('SELECT secret FROM auth.source_secrets WHERE source_id=?', (source_id,)).fetchone()
    return row['secret'] if row else None


def set_gitea(db: sqlite3.Connection, source_id: str, secret: str) -> None:
    """在当前事务写入指定 Gitea 实例的新密钥；存储错误透传。"""
    db.execute('INSERT OR REPLACE INTO auth.source_secrets VALUES (?, ?)', (source_id, secret))


def read_source(db: sqlite3.Connection, source: dict, manifest: SourceManifest | None) -> dict[str, str]:
    """返回当前实例已存的凭据；Gitea 无需 manifest，其他实例须传入当前清单。查询错误透传。"""
    if source['type'] == 'gitea':
        secret = read_gitea(db, source['id'])
        return {'secret': secret} if secret is not None else {}
    if manifest is None:
        raise ValueError('来源适配器不可用')
    return adapter_settings.read_credentials(db, 'source', source, manifest)
