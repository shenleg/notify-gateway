"""单管理员接管与认证；凭据只走请求体和独立凭据目录。"""

import hashlib
import secrets

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from .store import Store

router = APIRouter(prefix='/api')
admin = APIRouter()
_SESSION_SECONDS = 8 * 60 * 60  # 一个工作班次后重新认证


class _Account(BaseModel, extra='forbid'):
    username: str = Field(min_length=1, max_length=64, pattern=r'^[\w.-]+$')
    password: str = Field(min_length=12, max_length=256, pattern=r'\S')


class _Claim(_Account):
    token: str = Field(min_length=1, max_length=128)


def _digest(password: str, salt: bytes) -> bytes:
    # PBKDF2-HMAC-SHA256 采用 OWASP 推荐的 60 万次迭代，减缓离线猜测。
    return hashlib.pbkdf2_hmac('sha256', password.encode(), salt, 600_000)


def _session_key(request: Request) -> bytes:
    return hashlib.sha256(request.cookies.get('session', '').encode()).digest()


@router.get('/session')
def _session(request: Request):
    store = request.app.state.store
    with store.transaction(write=False) as db:
        row = db.execute('''SELECT username FROM admin, auth.sessions
                            WHERE digest=? AND expires>unixepoch()''', (_session_key(request),)).fetchone()
        return {'initialized': store.initialized(db), 'username': row['username'] if row else None}


def require_admin(request: Request) -> str:
    """校验请求会话并向管理接口提供当前账号；无有效会话返回 401。"""
    username = _session(request)['username']
    if not username:
        raise HTTPException(401, '请先登录')
    request.state.actor = username
    return username


def require_initialized(request: Request) -> None:
    """阻止接管前的正式接入；未初始化返回 503，不要求事件源持有管理会话。"""
    store = request.app.state.store
    with store.transaction(write=False) as db:
        if not store.initialized(db):
            raise HTTPException(503, '网关尚未初始化')


@router.post('/setup', status_code=201)
def _setup(request: Request, claim: _Claim):
    store = request.app.state.store
    with store.transaction() as db:
        if store.initialized(db):
            denied = HTTPException(409, '网关已初始化，请登录')
        elif not secrets.compare_digest(store.bootstrap.read_bytes().strip(), claim.token.encode()):
            denied = HTTPException(403, '初始化凭据不正确')
        else:
            denied = None
            salt = secrets.token_bytes(16)  # 每个账号独立的 128 位盐
            db.execute('INSERT INTO admin VALUES (1, ?)', (claim.username,))
            db.execute('INSERT INTO auth.password VALUES (1, ?, ?)', (salt, _digest(claim.password, salt)))
        Store.audit(db, claim.username if not denied else '匿名', 'setup', not denied)
    if denied:
        raise denied
    # 数据库提交才代表消费成功；崩溃后即使文件残留也不能再次接管。
    store.bootstrap.write_bytes(b'')
    return {'initialized': True}


@router.post('/login')
def _login(request: Request, account: _Account, response: Response):
    store = request.app.state.store
    with store.transaction(write=False) as db:
        row = db.execute('SELECT username, salt, digest FROM admin, auth.password').fetchone()
    # 不在写事务内进行慢哈希，避免让事件接入等候登录。
    valid = row is not None and secrets.compare_digest(
        _digest(account.password, row['salt']), row['digest']) and account.username == row['username']
    with store.transaction() as db:
        Store.audit(db, account.username if valid else '匿名', 'login', valid)
        if valid:
            token = secrets.token_urlsafe()
            db.execute('DELETE FROM auth.sessions WHERE expires<=unixepoch()')
            db.execute('INSERT INTO auth.sessions VALUES (?, unixepoch()+?)',
                       (hashlib.sha256(token.encode()).digest(), _SESSION_SECONDS))
    if not valid:
        raise HTTPException(401, '账号或密码不正确')
    response.set_cookie('session', token, max_age=_SESSION_SECONDS, httponly=True,
                        secure=request.url.scheme == 'https', samesite='strict', path='/api')
    return {'username': account.username}


@admin.post('/logout')
def _logout(request: Request, response: Response):
    with request.app.state.store.transaction() as db:
        db.execute('DELETE FROM auth.sessions WHERE digest=?', (_session_key(request),))
        Store.audit(db, request.state.actor, 'logout')
    response.delete_cookie('session', path='/api')
    return {'username': None}
