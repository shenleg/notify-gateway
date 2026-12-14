"""管理外置实例设置：普通字段归调用方的配置，敏感字段按角色、实例、适配器分区。"""

import json
import sqlite3

from .adapter_sdk import Manifest


def initialize(db: sqlite3.Connection) -> None:
    """在启动事务 db 中准备独立凭据分区；无返回值，存储异常透传。"""
    db.execute('''CREATE TABLE IF NOT EXISTS auth.adapter_settings (
        kind TEXT, instance_id TEXT, adapter_id TEXT, secrets TEXT NOT NULL,
        PRIMARY KEY(kind, instance_id, adapter_id))''')


def _current(db: sqlite3.Connection, kind: str, instance: dict, manifest: Manifest) -> dict[str, str]:
    row = db.execute('''SELECT secrets FROM auth.adapter_settings
                        WHERE kind=? AND instance_id=? AND adapter_id=?''',
                     (kind, instance['id'], manifest.id)).fetchone()
    # 升级后即便字段改成普通项，也不能把旧凭据当成普通配置回填。
    private = json.loads(row['secrets']) if row else {}
    values = {key: value for key, value in private.items() if key in manifest.sensitive_fields}
    public = manifest.public_settings(instance.get('settings', {}))
    return public | values


def read(db: sqlite3.Connection, kind: str, instance: dict, manifest: Manifest) -> dict[str, str]:
    """按 kind 和 instance 读当前清单可用的设置；缺少必填项抛 ValueError，数据库错误透传。"""
    values = _current(db, kind, instance, manifest)
    manifest.split_settings(values)
    return values


def update(db: sqlite3.Connection, kind: str, instance: dict, manifest: Manifest,
           changes: dict[str, str]) -> None:
    """将 changes 合并至 kind 下的 instance 并按 manifest 分离存储；校验或落盘异常透传。"""
    previous = _current(db, kind, instance, manifest)
    public, private = manifest.split_settings(previous | changes)
    instance['settings'] = public
    db.execute('INSERT OR REPLACE INTO auth.adapter_settings VALUES (?, ?, ?, ?)',
               (kind, instance['id'], manifest.id, json.dumps(private)))
