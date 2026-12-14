"""从部署人员和管理员可见的 HTTP 入口与持久化文件验证接管流程。"""

from concurrent.futures import ThreadPoolExecutor

import httpx
import yaml


ACCOUNT = {'username': 'tester', 'password': 'Only-fictitious-91'}


def test_claim_once(serve, tmp_path):
    """错误尝试不消耗凭据；并发接管仅一次成功，进程重启后也不可重复。"""
    with serve() as client:
        token = tmp_path / 'credentials/bootstrap'
        claim = {**ACCOUNT, 'token': token.read_text().strip()}
        assert client.post('/api/setup', json={**claim, 'token': '无效'}).status_code == 403
        assert client.post('/api/setup', json={**claim, 'password': 'short'}).status_code == 422

        def try_claim(_):
            """用独立连接模拟并发管理员，忽略序号，返回 HTTP 状态；网络错误透传。"""
            return httpx.post(f'{client.base_url}/api/setup', json=claim, trust_env=False).status_code

        with ThreadPoolExecutor(max_workers=2) as workers:
            assert sorted(workers.map(try_claim, range(2))) == [201, 409]
        assert not token.read_text().strip()
        assert client.post('/hooks/sample', json={}).status_code == 404
    with serve() as client:
        assert client.get('/api/session').json() == {'initialized': True, 'username': None}
        assert client.post('/api/setup', json=claim).status_code == 409
        assert not token.read_text().strip()


def test_login_and_audit(serve, tmp_path):
    """未登录无管理权限；重登可追溯操作，注销后旧会话不能复用。"""
    with serve() as client:
        token = (tmp_path / 'credentials/bootstrap').read_text().strip()
        assert client.post('/api/login', json=ACCOUNT).status_code == 401
        client.post('/api/setup', json={**ACCOUNT, 'token': token}).raise_for_status()
        assert client.get('/api/admin/audit').status_code == 401
        bad = client.post('/api/login', json={**ACCOUNT, 'password': 'bad-fictitious'})
        assert bad.status_code == 401
        assert client.get('/api/admin/settings').status_code == 401
        login = client.post('/api/login', json=ACCOUNT)
        assert login.status_code == 200
        assert 'httponly' in login.headers['set-cookie'].lower()
        assert 'samesite=strict' in login.headers['set-cookie'].lower()
        assert client.get('/api/session').json()['username'] == 'tester'
        assert client.get('/api/admin/settings').json() == {'gateway_name': '内网通知网关'}
        old = client.cookies['session']
        client.post('/api/admin/logout').raise_for_status()
        client.cookies.set('session', old)
        assert client.get('/api/admin/settings').status_code == 401
    with serve() as client:
        client.post('/api/login', json=ACCOUNT).raise_for_status()
        audit = client.get('/api/admin/audit')
        assert [(e['action'], e['success']) for e in audit.json()][:5] == [
            ('login', True), ('logout', True), ('login', True), ('login', False), ('setup', True)]
        assert audit.json()[0]['actor'] == 'tester'
        assert audit.json()[0]['time']
        config = (tmp_path / 'config/gateway.yaml').read_text()
        logs = (tmp_path / 'logs/system.log').read_text()
        for value in [token, ACCOUNT['password'], 'bad-fictitious', old]:
            assert value not in audit.text + config + logs


def test_no_secret_reflection_or_cross_origin_write(serve, tmp_path):
    """错误表单不能回显凭据；浏览器跨站请求不能修改状态。"""
    with serve() as client:
        claim = {**ACCOUNT, 'token': (tmp_path / 'credentials/bootstrap').read_text().strip()}
        bad = client.post('/api/setup', json={**claim, 'password': 'secret'})
        assert bad.status_code == 422 and 'secret' not in bad.text
        forged = client.post('/api/setup', json=claim, headers={'Origin': 'https://other.example'})
        assert forged.status_code == 403
        assert client.get('/api/session').headers['cache-control'] == 'no-store'
        assert client.get('/api/session').json()['initialized'] is False


def test_first_boot(serve, tmp_path):
    """首次启动生成无接入实例的配置和私密初始化凭据，未接管时拒绝接入。"""
    with serve() as client:
        assert client.get('/api/session').json() == {'initialized': False, 'username': None}
        assert client.get('/api/admin/settings').status_code == 401
        assert client.post('/hooks/sample', json={}).status_code == 503
        config = (tmp_path / 'config/gateway.yaml').read_text()
        assert yaml.safe_load(config) == {'gateway_name': '内网通知网关', 'sources': [], 'channels': []}
        token = tmp_path / 'credentials/bootstrap'
        assert token.stat().st_mode & 0o077 == 0
        assert (tmp_path / 'credentials/admin.sqlite3').stat().st_mode & 0o077 == 0
        assert token.read_text().strip() and token.read_text().strip() not in config
        assert (tmp_path / 'logs/system.log').stat().st_size > 0
