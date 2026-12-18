"""管理外置实例设置：普通字段归调用方的配置，敏感字段按角色、实例、适配器分区。"""

import json
import sqlite3

from gateway.adapter_sdk import Manifest


def initialize(db: sqlite3.Connection) -> None:
    """在启动事务 db 中准备独立凭据分区；无返回值，存储异常透传。"""
    db.execute('''CREATE TABLE IF NOT EXISTS auth.adapter_settings (
        kind TEXT, instance_id TEXT, adapter_id TEXT, secrets TEXT NOT NULL,
        PRIMARY KEY(kind, instance_id, adapter_id))''')
    if 'address' not in {row['name'] for row in db.execute('PRAGMA auth.table_info(adapter_settings)')}:
        db.execute('ALTER TABLE auth.adapter_settings ADD COLUMN address TEXT')


def _current(db: sqlite3.Connection, kind: str, instance: dict, manifest: Manifest) -> dict[str, str]:
    row = db.execute('''SELECT secrets, address FROM auth.adapter_settings
                        WHERE kind=? AND instance_id=? AND adapter_id=?''',
                     (kind, instance['id'], manifest.id)).fetchone()
    # 升级后即便字段改成普通项，也不能把旧凭据当成普通配置回填。
    private = json.loads(row['secrets']) if row else {}
    values = {key: value for key, value in private.items() if key in manifest.sensitive_fields}
    public = manifest.public_settings(instance.get('settings', {}))
    if kind == 'channel' and values and row['address'] != public.get('address'):
        raise ValueError('渠道凭据未授权此地址，请通过表单重新设置')
    return public | values


def read(db: sqlite3.Connection, kind: str, instance: dict, manifest: Manifest) -> dict[str, str]:
    """按 kind 和 instance 读当前清单可用的设置；缺少必填项抛 ValueError，数据库错误透传。"""
    values = _current(db, kind, instance, manifest)
    manifest.split_settings(values)
    return values


def read_credentials(db: sqlite3.Connection, kind: str, instance: dict, manifest: Manifest) -> dict[str, str]:
    """返回实例中仍由 manifest 声明为敏感的已存字段，不要求普通设置完整；读取或授权错误透传。"""
    values = _current(db, kind, instance, manifest)
    return {key: values[key] for key in manifest.sensitive_fields if key in values}


def update(db: sqlite3.Connection, kind: str, instance: dict, manifest: Manifest,
           changes: dict[str, str]) -> None:
    """将 changes 合并至 kind 下的 instance 并按 manifest 分离存储；校验或落盘异常透传。"""
    previous = _current(db, kind, instance, manifest)
    public, private = manifest.split_settings(previous | changes)
    address = public['address'] if kind == 'channel' else None
    # 不能把留空保留的任一凭据（含可选项）带到新端点；授权与凭据在同一事务内替换。
    if kind == 'channel' and previous.get('address') != address and private.keys() - changes.keys():
        raise ValueError('更换地址时须重新填写渠道凭据')
    instance['settings'] = public
    db.execute('''INSERT OR REPLACE INTO auth.adapter_settings(kind, instance_id, adapter_id, secrets, address)
                  VALUES (?, ?, ?, ?, ?)''', (kind, instance['id'], manifest.id, json.dumps(private), address))
