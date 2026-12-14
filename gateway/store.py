"""管理宿主机数据目录；普通配置、业务数据、凭据和日志分开保存。"""

import os
import secrets
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path

import yaml


class Store:
    """在 home 初始化运行目录并提供事务入口；权限或存储不可用时阻止服务启动。"""

    def __init__(self, home: Path):
        self.home = home
        for name in ('config', 'credentials', 'data', 'logs'):
            (home / name).mkdir(mode=0o700, parents=True, exist_ok=True)
        self.config_path = home / 'config/gateway.yaml'
        self.bootstrap = home / 'credentials/bootstrap'
        if not self.config_path.exists():
            defaults = {'gateway_name': '内网通知网关', 'sources': [], 'channels': []}
            self.config_path.write_text(yaml.safe_dump(defaults, allow_unicode=True))
        (home / 'credentials').chmod(0o700)
        self.credentials = home / 'credentials/admin.sqlite3'
        if self.credentials.exists():
            self.credentials.chmod(0o600)
        else:
            self.credentials.touch(mode=0o600, exist_ok=False)
        with self.transaction() as db:
            # 接管标记保留在业务库，凭据挂载丢失时不能重新开放初始化。
            db.execute('''CREATE TABLE IF NOT EXISTS admin (
                id INTEGER PRIMARY KEY CHECK (id=1), username TEXT NOT NULL)''')
            db.execute('''CREATE TABLE IF NOT EXISTS auth.password (
                id INTEGER PRIMARY KEY CHECK (id=1), salt BLOB NOT NULL, digest BLOB NOT NULL)''')
            db.execute('''CREATE TABLE IF NOT EXISTS auth.sessions (
                digest BLOB PRIMARY KEY, expires INTEGER NOT NULL)''')
            db.execute('''CREATE TABLE IF NOT EXISTS auth.channel_tokens (
                channel_id TEXT PRIMARY KEY, token TEXT NOT NULL)''')
            db.execute('''CREATE TABLE IF NOT EXISTS channel_tests (
                id INTEGER PRIMARY KEY, time TEXT NOT NULL, channel_id TEXT NOT NULL,
                name TEXT NOT NULL, status TEXT NOT NULL, detail TEXT NOT NULL, http_status INTEGER)''')
            db.execute('''CREATE TABLE IF NOT EXISTS audit (
                id INTEGER PRIMARY KEY, time TEXT NOT NULL, actor TEXT NOT NULL,
                action TEXT NOT NULL, success INTEGER NOT NULL)''')
            if self.initialized(db):
                if not db.execute('SELECT 1 FROM auth.password').fetchone():
                    raise RuntimeError('管理员凭据缺失，请检查凭据目录')
                if self.bootstrap.exists() and self.bootstrap.stat().st_size:
                    self.bootstrap.write_bytes(b'')
            elif db.execute('SELECT 1 FROM auth.password').fetchone():
                raise RuntimeError('管理员数据缺失，请检查数据目录')
            elif not self.bootstrap.exists():
                # 直接以私有权限创建，避免先写再 chmod 的短暂泄露窗口。
                fd = os.open(self.bootstrap, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                with os.fdopen(fd, 'w') as out:
                    out.write(secrets.token_urlsafe() + '\n')
        with (home / 'logs/system.log').open('a') as log:
            log.write(f'{datetime.now(UTC).isoformat()} 网关启动\n')

    def read_config(self) -> dict:
        """返回当前普通配置快照；文件或解析错误透传，修改前须先进入写事务。"""
        return yaml.safe_load(self.config_path.read_text())

    def write_config(self, config: dict) -> None:
        """在调用方写事务中原子替换完整配置；序列化或落盘失败抛出并保留原文件。"""
        # 所有表单在获得同一把写锁后才读配置，避免并发更新覆盖其他分区。
        pending = self.config_path.with_suffix('.pending')
        pending.write_text(yaml.safe_dump(config, allow_unicode=True, sort_keys=False))
        pending.replace(self.config_path)

    @contextmanager
    def transaction(self, *, write: bool = True) -> Iterator[sqlite3.Connection]:
        """提供本次操作的独立连接；写操作先获锁，异常时回滚并透传。"""
        with closing(sqlite3.connect(self.home / 'data/gateway.sqlite3')) as db, db:
            db.row_factory = sqlite3.Row
            # SQLite 默认回滚日志让跨库写入原子提交；不要单独对主库开启 WAL。
            db.execute('ATTACH DATABASE ? AS auth', (str(self.credentials),))
            db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            yield db

    @staticmethod
    def audit(db: sqlite3.Connection, actor: str, action: str, success: bool = True) -> None:
        """在调用方事务中记录账号、固定操作标识与结果；写入异常由调用方处理。"""
        db.execute('INSERT INTO audit(time, actor, action, success) VALUES (?, ?, ?, ?)',
                   (datetime.now(UTC).isoformat(), actor, action, success))

    @staticmethod
    def initialized(db: sqlite3.Connection) -> bool:
        """在当前事务中判断是否已接管；读取失败透传，不能视为未初始化。"""
        return db.execute('SELECT 1 FROM admin').fetchone() is not None
