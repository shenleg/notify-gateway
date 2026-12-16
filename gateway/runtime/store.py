"""管理宿主机数据目录；普通配置、业务数据、凭据和日志分开保存。"""

import json
import os
import secrets
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path

import yaml

from .config_schema import ConfigError, Schema, parse_yaml


class Store:
    """管理 home 下的持久化数据；migrate_config 可在校验前升级旧格式，失败时阻止不兼容的配置生效。"""

    def __init__(self, home: Path, *, migrate_config: Callable[[dict], dict] | None = None):
        self.home = home
        self._migrate_config = migrate_config
        for name in ('config', 'credentials', 'data', 'logs'):
            (home / name).mkdir(mode=0o700, parents=True, exist_ok=True)
        self.config_path = home / 'config/gateway.yaml'
        self._db = ContextVar('store_connection', default=None)
        self._schema = Schema()
        self._observed = None
        # 诊断日志在业务库故障时仍需应用最近一次有效脱敏配置。
        self.sensitive_fields = []
        self.config_error = None
        self.bootstrap = home / 'credentials/bootstrap'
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
                channel_id TEXT PRIMARY KEY, token TEXT NOT NULL, url TEXT)''')
            columns = {row['name'] for row in db.execute('PRAGMA auth.table_info(channel_tokens)')}
            # 老实例只有 Bearer 令牌；默认绑定保留已有授权，不把它转换成其他认证方式。
            for name, definition in {'url': 'TEXT', 'auth_mode': "TEXT NOT NULL DEFAULT 'bearer'",
                                     'auth_header': 'TEXT', 'signing_secret': 'TEXT',
                                     'signature_header': 'TEXT'}.items():
                if name not in columns:
                    db.execute(f'ALTER TABLE auth.channel_tokens ADD COLUMN {name} {definition}')
            db.execute('''CREATE TABLE IF NOT EXISTS channel_tests (
                id INTEGER PRIMARY KEY, time TEXT NOT NULL, channel_id TEXT NOT NULL,
                name TEXT NOT NULL, status TEXT NOT NULL, detail TEXT NOT NULL, http_status INTEGER)''')
            db.execute('''CREATE TABLE IF NOT EXISTS audit (
                id INTEGER PRIMARY KEY, time TEXT NOT NULL, actor TEXT NOT NULL,
                action TEXT NOT NULL, success INTEGER NOT NULL)''')
            if 'details' not in {row['name'] for row in db.execute('PRAGMA table_info(audit)')}:
                db.execute('ALTER TABLE audit ADD COLUMN details TEXT')
            db.execute('''CREATE TABLE IF NOT EXISTS config_versions (
                version INTEGER PRIMARY KEY, time TEXT NOT NULL, yaml TEXT NOT NULL)''')
            # 已有历史时，配置挂载缺失是读取故障，不应生成空白版本覆盖实例。
            if not self.config_path.exists() and not self.current_version(db):
                defaults = {'gateway_name': '内网通知网关', 'sources': [], 'channels': []}
                self.config_path.write_text(yaml.safe_dump(defaults, allow_unicode=True))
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

    def register_config(self, key: str, validator: Callable) -> None:
        """注册可选顶层 key 的普通值校验器 validator(value)；重复注册抛出 ValueError。"""
        if key in self._schema.sections or key in self._schema.instances:
            raise ValueError('配置分区已注册')
        self._schema.sections[key] = validator

    def register_instance(self, section: str, kind: str, validator: Callable) -> None:
        """为来源或渠道 section 注册 kind 的实例校验器 validator(item)；非法或重复注册抛出 ValueError。"""
        registry = self._schema.instances.get(section)
        if registry is None or kind in registry:
            raise ValueError('实例分区无效或类型已注册')
        registry[kind] = validator

    def register_config_check(self, validator: Callable) -> None:
        """添加只读的跨分区检查 validator(config, db)；无返回值，校验时以 ValueError 表示拒绝。"""
        self._schema.checks.append(validator)

    def read_config(self) -> dict:
        """返回宿主配置副本；手改错误沿用最后有效版本，无可用版本时拒绝启动。"""
        db = self._db.get()
        if db is None:
            with self.transaction():
                return self.read_config()
        if self._observed is None:
            # 注册完全部模块后才首次加载，此时启动流程尚未对外服务。
            self._observed = self._file_stamp()
            self._reload(db)
        return yaml.safe_load(self.current_version(db)['yaml'])

    @staticmethod
    def current_version(db: sqlite3.Connection) -> sqlite3.Row | None:
        """在 db 中返回最后通过校验的普通配置版本，首次加载前为空；查询失败透传。"""
        return db.execute('SELECT * FROM config_versions ORDER BY version DESC LIMIT 1').fetchone()

    def _file_stamp(self):
        try:
            stat = self.config_path.stat()
            return stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns
        except OSError:
            return ()

    def _normalize(self, config):
        return self._migrate_config(config) if self._migrate_config else config

    def _reload(self, db):
        previous = self.current_version(db)
        saved = parse_yaml(previous['yaml']) if previous else None
        try:
            config = parse_yaml(self.config_path.read_text())
            normalized = self._normalize(config)
            self._schema.validate(normalized, db, saved)
            text = yaml.safe_dump(normalized, allow_unicode=True, sort_keys=False)
            if normalized is not config:
                self._replace_file(text)
        except ConfigError as exc:
            self.config_error = str(exc)
        except (OSError, UnicodeError):
            self.config_error = '无法读取或迁移 config/gateway.yaml，请检查文件权限和 UTF-8 编码'
        else:
            self.config_error = None
            self.sensitive_fields[:] = normalized.get('sensitive_fields', [])
            if not previous or previous['yaml'] != text:
                self._snapshot(db, text)
                if previous:
                    self.audit(db, '宿主机', 'config.reload')
            return
        if not previous:
            raise RuntimeError(self.config_error)
        # 外部文件可能在启动前就损坏；升级旧快照，但不能覆盖需要管理员修复的文件。
        normalized = self._normalize(saved)
        if normalized is not saved:
            self._schema.validate(normalized, db, saved)
            self._snapshot(db, yaml.safe_dump(normalized, allow_unicode=True, sort_keys=False))
        self.sensitive_fields[:] = normalized.get('sensitive_fields', [])
        self.audit(db, '宿主机', 'config.reload', False)

    @staticmethod
    def _snapshot(db, text):
        db.execute('INSERT INTO config_versions(time, yaml) VALUES (?, ?)',
                   (datetime.now(UTC).isoformat(), text))

    def _replace_file(self, text):
        pending = self.config_path.with_suffix('.pending')
        pending.write_text(text)
        pending.replace(self.config_path)

    def write_config(self, config: dict) -> None:
        """升级旧格式、校验配置并原子替换文件；须在写事务中调用，失败时透传异常。"""
        # 所有表单在获得同一把写锁后才读配置，避免并发更新覆盖其他分区。
        db = self._db.get()
        previous = self.current_version(db)
        config = self._normalize(config)
        self._schema.validate(config, db, yaml.safe_load(previous['yaml']) if previous else None)
        text = yaml.safe_dump(config, allow_unicode=True, sort_keys=False)
        self._snapshot(db, text)
        self._replace_file(text)
        self.config_error = None
        self.sensitive_fields[:] = config.get('sensitive_fields', [])

    def check_ready(self) -> str:
        """在队列写事务中检查生效配置，返回正常、回退或无效状态；存储异常透传。"""
        # 探针不能在挂载丢失时创建空库；限时取写锁，为容器的三秒 HTTP 超时留出余量。
        if not self.credentials.is_file() or not (self.home / 'data/gateway.sqlite3').is_file():
            raise sqlite3.OperationalError('存储不可用')
        with self.transaction(timeout=1) as db:
            db.execute('SELECT 1 FROM auth.sessions LIMIT 1')
            db.execute('SELECT 1 FROM deliveries LIMIT 1')
            current = self.current_version(db)
            if not current:
                return 'invalid'
            try:
                # 上次有效版本仍须通过校验；原样保留的失载实例不影响其他实例就绪。
                config = parse_yaml(current['yaml'])
                self._schema.validate(config, db, previous=config)
            except ConfigError:
                return 'invalid'
            return 'fallback' if self.config_error else 'ok'

    @contextmanager
    def transaction(self, *, write: bool = True, timeout: float = 5) -> Iterator[sqlite3.Connection]:
        """提供独立连接；write 预取写锁，timeout 指定等锁秒数（默认沿用 SQLite 驱动），异常回滚并透传。"""
        with closing(sqlite3.connect(self.home / 'data/gateway.sqlite3', timeout=timeout)) as db, db:
            db.row_factory = sqlite3.Row
            # SQLite 默认回滚日志让跨库写入原子提交；不要单独对主库开启 WAL。
            db.execute('ATTACH DATABASE ? AS auth', (str(self.credentials),))
            # 在业务事务前单独确认宿主修改：一次停用导致上报返回 403，也不能撤销热加载。
            if self._observed is not None and self._file_stamp() != self._observed:
                with db:
                    db.execute('BEGIN IMMEDIATE')
                    stamp = self._file_stamp()
                    if stamp != self._observed:
                        self._reload(db)
                self._observed = stamp
            db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            token = self._db.set(db)
            try:
                yield db
            finally:
                self._db.reset(token)

    @staticmethod
    def audit(db: sqlite3.Connection, actor: str, action: str, success: bool = True,
              *, details: dict | None = None) -> None:
        """在 db 事务内记录 actor 的 action、是否执行及可选脱敏详情；写入错误透传。"""
        values = (datetime.now(UTC).isoformat(), actor, action, success)
        if details is None:
            # 离线备份和恢复也会审计，源数据库可能尚未执行启动迁移。
            db.execute('INSERT INTO audit(time, actor, action, success) VALUES (?, ?, ?, ?)', values)
        else:
            db.execute('INSERT INTO audit(time, actor, action, success, details) VALUES (?, ?, ?, ?, ?)',
                       (*values, json.dumps(details, ensure_ascii=False)))

    @staticmethod
    def initialized(db: sqlite3.Connection) -> bool:
        """在当前事务中判断是否已接管；读取失败透传，不能视为未初始化。"""
        return db.execute('SELECT 1 FROM admin').fetchone() is not None
