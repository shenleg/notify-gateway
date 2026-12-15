"""管理员查看、导出、编辑与回滚普通 YAML，所有变更通过 Store 统一校验和留痕。"""

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from .config_schema import ConfigError, parse_yaml


admin = APIRouter(prefix='/config')


class _Expected(BaseModel, extra='forbid'):
    version: int = Field(strict=True, gt=0)


class _Draft(_Expected):
    yaml: str


@admin.get('')
def _current(request: Request):
    store = request.app.state.store
    with store.transaction(write=False) as db:
        return dict(store.current_version(db)) | {'error': store.config_error}


@admin.get('/export')
def _export(request: Request):
    store = request.app.state.store
    with store.transaction() as db:
        # 绝不直接返回磁盘原文，未通过校验的改动和注释可能包含凭据。
        text = store.current_version(db)['yaml']
        store.audit(db, request.state.actor, 'config.export')
        return Response(text, media_type='application/yaml',
                        headers={'Content-Disposition': 'attachment; filename="gateway.yaml"'})


@admin.get('/versions')
def _versions(request: Request):
    with request.app.state.store.transaction(write=False) as db:
        return [dict(row) for row in db.execute('SELECT version, time FROM config_versions ORDER BY version DESC')]


def _lookup(db, version):
    row = db.execute('SELECT * FROM config_versions WHERE version=?', (version,)).fetchone()
    if not row:
        raise HTTPException(404, '未找到该配置版本')
    return dict(row)


@admin.get('/versions/{version}')
def _version(request: Request, version: int):
    with request.app.state.store.transaction(write=False) as db:
        return _lookup(db, version)


@admin.put('')
def _save(request: Request, draft: _Draft):
    return _apply(request, draft.version, text=draft.yaml)


@admin.post('/versions/{version}/rollback')
def _rollback(request: Request, version: int, expected: _Expected):
    return _apply(request, expected.version, restore=version)


def _apply(request, expected, *, text=None, restore=None):
    store = request.app.state.store
    action = 'config.save' if restore is None else 'config.rollback'
    with store.transaction() as db:
        try:
            if expected != store.current_version(db)['version']:
                raise HTTPException(409, '配置版本已更新，请刷新后重新编辑')
            if restore is not None:
                text = _lookup(db, restore)['yaml']
            store.write_config(parse_yaml(text))
        except (ConfigError, HTTPException) as exc:
            # 在审计事务提交后再返回错误，避免异常回滚失败记录。
            failure = exc
            store.audit(db, request.state.actor, action, False)
        else:
            store.audit(db, request.state.actor, action)
            return dict(store.current_version(db)) | {'error': None}
    raise failure
