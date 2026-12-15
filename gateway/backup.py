"""离线运维命令：从运行中的网关取得一致快照，在全新目录恢复。"""

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import sys
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from tempfile import mkdtemp

from gateway.runtime.store import Store

# 快照不能直接作为运行目录，必须经恢复命令处理会话和历史投递。
_FILES = {
    'auth': ('credentials/admin.sqlite3', 'credentials/auth.sqlite3'),
    'runtime': ('logs/runtime.sqlite3', 'logs.sqlite3'),
    'main': ('data/gateway.sqlite3', 'business.sqlite3'),
}


def _manifest(snapshot: Path) -> dict:
    # 只读固定文件名，不接受清单提供的路径。摘要检测混装或传输损坏，不代替来源认证。
    hashes = {}
    for _, filename in _FILES.values():
        with (snapshot / filename).open('rb') as stream:
            hashes[filename] = hashlib.file_digest(stream, 'sha256').hexdigest()
    return {'format': 1, 'sha256': hashes}


def _backup(home: Path, snapshot: Path) -> None:
    with closing(sqlite3.connect((home / _FILES['main'][0]).as_uri() + '?mode=rw', uri=True)) as db:
        db.execute('ATTACH DATABASE ? AS auth', ((home / _FILES['auth'][0]).as_uri() + '?mode=ro',))
        db.execute('ATTACH DATABASE ? AS runtime', ((home / _FILES['runtime'][0]).as_uri() + '?mode=ro',))
        with db:
            # 先在同一读事务中固定三个库的快照；不能逐库独立读，否则可能把新地址配上旧令牌。
            db.execute('BEGIN')
            if not db.execute('SELECT 1 FROM admin, auth.password, runtime.system LIMIT 1').fetchone():
                raise ValueError('请先完成网关初始化')
            snapshot.mkdir(mode=0o700)
            (snapshot / 'credentials').mkdir(mode=0o700)
            for name, (_, filename) in _FILES.items():
                with closing(sqlite3.connect(snapshot / filename)) as destination:
                    db.backup(destination, name=name)
        (snapshot / 'manifest.json').write_text(json.dumps(_manifest(snapshot)))
        with db:
            Store.audit(db, '宿主机', 'backup')


def _hold_history(db: sqlite3.Connection) -> None:
    # 恢复不是原机重启。快照之后原机仍能完成投递，连尚未生成任务的事件也不能重新结算。
    db.execute("""UPDATE events SET status='recovery_hold',
                  reason='备份时待处理，原机可能已发送；请按追踪 ID 核对原机记录，暂不自动处理'
                  WHERE status='pending'""")
    db.execute("""UPDATE attempts SET status='unknown', finished_at=?,
                  detail='备份恢复：发送中断，可能已发送，请核对接收端记录'
                  WHERE status='sending'""", (datetime.now(UTC).isoformat(),))
    columns = {row['name'] for row in db.execute('PRAGMA table_info(deliveries)')}
    if 'recovery_status' not in columns:
        db.execute('ALTER TABLE deliveries ADD COLUMN recovery_status TEXT')
    if 'next_retry_at' in columns:
        db.execute('UPDATE deliveries SET next_retry_at=NULL WHERE next_retry_at IS NOT NULL')
    # 排除不可再发的终态而非枚举调度状态，避免漏掉等待重试、暂停或未来新增的状态。
    db.execute("""UPDATE deliveries SET recovery_status=status, status='recovery_hold'
                  WHERE status NOT IN ('success', 'cancelled', 'recovery_hold', 'transport_acknowledged', 'partial')""")


def _restore(snapshot: Path, home: Path) -> None:
    if json.loads((snapshot / 'manifest.json').read_text()) != _manifest(snapshot):
        raise ValueError('快照校验失败')
    # 先在同一文件系统的私有暂存目录完成恢复，任何失败都不能发布未冻结的运行目录。
    stage = Path(mkdtemp(prefix=f'.{home.name}-restore-', dir=home.parent))
    for name in ('config', 'credentials', 'data', 'logs'):
        (stage / name).mkdir(mode=0o700)
    for filename, saved in _FILES.values():
        shutil.copyfile(snapshot / saved, stage / filename)
    with closing(sqlite3.connect(stage / _FILES['main'][0])) as db, db:
        db.row_factory = sqlite3.Row
        db.execute('ATTACH DATABASE ? AS auth', (str(stage / _FILES['auth'][0]),))
        db.execute('DELETE FROM auth.sessions')
        # 磁盘上的手改草稿可能无效或尚未提交；仅还原与凭据同一时刻的有效版本。
        (stage / 'config/gateway.yaml').write_text(Store.current_version(db)['yaml'], encoding='utf-8')
        _hold_history(db)
        held = db.execute("SELECT count(*) FROM deliveries WHERE status='recovery_hold'").fetchone()[0]
        events = db.execute("SELECT count(*) FROM events WHERE status='recovery_hold'").fetchone()[0]
        Store.audit(db, '宿主机', 'restore')
    (stage / 'logs/system.log').touch(mode=0o600)
    home.mkdir(mode=0o700)  # 以独占创建拒绝覆盖，包括已存在的空目录。
    stage.rename(home)
    print(f'待核对：{held} 个投递任务、{events} 个待处理事件。原机可能已发送，已停止自动处理。')


def _main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('backup', 'restore'))
    parser.add_argument('source', type=Path, help='源运行目录或快照目录')
    parser.add_argument('target', type=Path, help='尚不存在的快照目录或运行目录')
    args = parser.parse_args()
    os.umask(0o077)  # 从创建时保护所有文件，包括 SQLite 临时日志。
    action = _backup if args.action == 'backup' else _restore
    try:
        action(args.source.absolute(), args.target.absolute())
    except FileExistsError:
        print('目标已存在，请指定全新的目录。', file=sys.stderr)
        return 1
    except (OSError, sqlite3.Error, ValueError):
        print('操作失败，请检查源数据完整性、校验清单及目录权限；不要使用未完成的副本。', file=sys.stderr)
        return 1
    print('备份完成' if args.action == 'backup' else '恢复完成')
    return 0


if __name__ == '__main__':
    sys.exit(_main())
