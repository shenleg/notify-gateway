"""从真实网关入口验证 Gitea 实例配置、可靠接收和事件处理记录。"""

import hmac
import json
import os
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from uuid import uuid4

import yaml
from playwright.sync_api import expect, sync_playwright


_ACCOUNT = {'username': 'dev', 'password': 'fictitious-account-only'}
_SOURCES = '/api/admin/sources'
_EVENTS = '/api/admin/events'
_SECRET = 'fictional-source-alpha'


def _login(client, home):
    """用 home 下的初始化凭据接管 client 对应网关并登录；无返回值，HTTP 错误透传。"""
    token = (home / 'credentials/bootstrap').read_text().strip()
    client.post('/api/setup', json={**_ACCOUNT, 'token': token}).raise_for_status()
    client.post('/api/login', json=_ACCOUNT).raise_for_status()


def _create(client, name='研发', secret=_SECRET):
    """用管理员 client 新建指定名称和测试凭据的实例，返回实例 ID；请求失败透传。"""
    response = client.post(_SOURCES, json={'type': 'gitea', 'name': name, 'secret': secret})
    response.raise_for_status()
    assert secret not in response.text
    return response.json()['id']


def test_source_config_and_audit(serve, tmp_path):
    """不同实例独立启停和换密，普通配置、审计及错误响应不暴露凭据。"""
    with serve() as client:
        assert client.get(_SOURCES).status_code == 401
        _login(client, tmp_path)
        one = _create(client)
        two = _create(client, '测试', 'fictional-source-beta')
        assert one != two
        path = f'{_SOURCES}/{one}'
        invalid = client.patch(path, json={'secret': '  ', 'enabled': False})
        assert invalid.status_code == 422
        client.patch(path, json={'enabled': False}).raise_for_status()
        new_secret = 'fictional-source-new'
        rotated = client.patch(path, json={'secret': new_secret})
        rotated.raise_for_status()
        client.put('/api/admin/settings', json={'gateway_name': '示例'}).raise_for_status()
        config = (tmp_path / 'config/gateway.yaml').read_text()
        sources = client.get(_SOURCES)
        assert sources.json() == yaml.safe_load(config)['sources'] == [
            {'id': one, 'type': 'gitea', 'name': '研发', 'enabled': False},
            {'id': two, 'type': 'gitea', 'name': '测试', 'enabled': True},
        ]
        audit = client.get('/api/admin/audit')
        assert [e['action'] for e in audit.json() if e['action'].startswith('source.')] == [
            'source.rotate', 'source.disable', 'source.create', 'source.create']
        credentials = client.post(path + '/credentials').raise_for_status()
        assert credentials.json() == {'secret': new_secret} and credentials.headers['cache-control'] == 'no-store'
        assert client.post(f'{_SOURCES}/{two}/credentials').raise_for_status().json() == {'secret': 'fictional-source-beta'}
        assert client.post(path + '/credentials', headers={'Origin': 'http://foreign.test'}).status_code == 403
        audit = client.get('/api/admin/audit').raise_for_status()
        assert audit.json()[0]['action'] == 'source.credentials.view'
        assert audit.json()[0]['details'] == {'source_id': two}
        for secret in (_SECRET, 'fictional-source-beta', new_secret):
            assert secret not in config + sources.text + rotated.text + audit.text
        client.post('/api/admin/logout').raise_for_status()
        assert client.post(path + '/credentials').status_code == 401


# 根据 Gitea 28.1.0 原生 JSON Push 的字段构造；提交时间不等于推送时间。
_PUSH = {
    'repository': {'id': 71, 'full_name': 'lab/game', 'default_branch': 'main'},
    'ref': 'refs/heads/release/v1', 'before': 'a' * 40, 'after': 'b' * 40,
    'sender': {'login': 'alice'}, 'pusher': {'login': 'alice'},
    'head_commit': {'timestamp': '2026-12-10T12:00:00+08:00', 'message': '修复启动'},
}


def _push(client, source, secret=_SECRET, payload=_PUSH, headers=None):
    """将 payload 用测试 secret 签名，允许覆盖请求头；返回 client 发往 source 的响应，网络异常透传。"""
    # 故意保留缩进和中文，验签必须使用原始字节而非重新序列化结果。
    raw = json.dumps(payload, ensure_ascii=False, indent=2).encode()
    signed = {
        'Content-Type': 'application/json; charset=utf-8', 'X-Gitea-Event-Type': 'push',
        'X-Gitea-Event': 'push', 'X-Gitea-Delivery': str(uuid4()),
        'X-Gitea-Signature': hmac.new(secret.encode(), raw, 'sha256').hexdigest(),
    }
    return client.post(f'/hooks/{source}', content=raw, headers=signed | (headers or {}))


def _records(client):
    """通过管理 client 读取处理完成的事件列表，超时抛断言异常，HTTP 错误透传。"""
    deadline = time.monotonic() + 5  # 为后台异步处理预留时间。
    while time.monotonic() < deadline:
        records = client.get(_EVENTS).raise_for_status().json()
        if not any(event['status'] == 'pending' for event in records):
            return records
        time.sleep(0.05)
    raise AssertionError('后台未完成事件处理')


def test_push_record(serve, tmp_path):
    """通过实例地址和原始字节签名接收 Push，可用追踪 ID 查到业务事实和未匹配原因。"""
    with serve() as client:
        _login(client, tmp_path)
        source = _create(client)
        response = _push(client, source, payload={**_PUSH, 'source_id': 'foreign', 'token': 'secret-body'},
                         headers={'Authorization': 'Bearer secret-header'})
        assert response.status_code == 202
        [event] = _records(client)
        assert event['source_id'] == source and event['type'] == 'gitea.push'
        assert event['trace_id'] == response.json()['trace_id']
        assert event['event_id'] and event['event_id'] != event['trace_id']
        assert event['repository'] == 'lab/game' and event['branch'] == 'release/v1'
        assert event['actor'] == 'alice'
        assert event['data']['head_commit']['timestamp'] == '2026-12-10T12:00:00+08:00'
        assert event['data']['repository']['default_branch'] == 'main'
        assert datetime.fromisoformat(event['received_at']).tzinfo
        assert event['occurred_at'] is None
        assert event['status'] == 'unmatched' and '未匹配' in event['reason']
        public = client.get(_EVENTS).text + response.text + (tmp_path / 'logs/system.log').read_text()
        for secret in (_SECRET, 'secret-body', 'secret-header', response.request.headers['X-Gitea-Signature']):
            assert secret not in public
        client.post('/api/admin/logout').raise_for_status()
        assert client.get(_EVENTS).status_code == 401


def test_event_redaction_before_storage(serve, tmp_path):
    """事件和诊断按同一配置在落盘前脱敏，不影响验签、去重和其他业务字段。"""
    with serve() as client:
        _login(client, tmp_path)
        source = _create(client)
        endpoint = '/api/admin/logs/settings'
        client.put(endpoint, json={'sensitive_fields': ['Message', 'login', 'actor']}).raise_for_status()
        payload = _PUSH | {'head_commit': {'message': 'private-commit'}, 'sender': {'login': 'private-login'}}
        receipt = _push(client, source, payload=payload).raise_for_status().json()
        assert _push(client, source, payload=payload).json() == {'trace_id': receipt['trace_id'], 'duplicate': True}
        # 移除规则后重读，排除只在响应序列化时遮蔽、实际仍存明文的实现。
        client.put(endpoint, json={'sensitive_fields': []}).raise_for_status()
        [event] = _records(client)
        assert event['actor'] == event['data']['sender']['login'] == '***'
        assert event['data']['head_commit']['message'] == '***'
        assert event['repository'] == 'lab/game' and event['duplicates'] == 1
        for folder in ('data', 'logs'):
            for path in (tmp_path / folder).glob('*'):
                contents = path.read_bytes()
                assert b'private-commit' not in contents and b'private-login' not in contents


def test_source_isolation_and_rotation(serve, tmp_path):
    """拒绝串用密钥、空签名、停用和旧密钥，其他实例及重新启用不受影响。"""
    with serve() as client:
        _login(client, tmp_path)
        one = _create(client)
        other = 'fictional-source-beta'
        two = _create(client, '测试', other)
        assert _push(client, one, other).status_code == 401
        assert _push(client, one, headers={'X-Gitea-Signature': ''}).status_code == 401
        path = f'{_SOURCES}/{one}'
        client.patch(path, json={'enabled': False}).raise_for_status()
        assert _push(client, one).status_code == 403
        assert not _records(client)
        _push(client, two, other).raise_for_status()
        new_secret = 'fictional-new'
        client.patch(path, json={'secret': new_secret, 'enabled': True}).raise_for_status()
        assert _push(client, one).status_code == 401
        _push(client, one, new_secret).raise_for_status()
        assert {e['source_id'] for e in _records(client)} == {one, two}


def test_invalid_push_never_accepted(serve, tmp_path):
    """不以兼容事件头代替精确类型；协议、身份字段和业务事实不合法时不能生成事件。"""
    with serve() as client:
        _login(client, tmp_path)
        source = _create(client)
        assert _push(client, source, headers={'X-Gitea-Event-Type': 'issues'}).status_code == 422
        assert _push(client, source, headers={'Content-Type': 'text/plain'}).status_code == 415
        for broken in [{'ref': 42}, {'ref': 'refs/heads/'}, {'repository': {'id': 0}},
                       {'sender': None}, {'before': ''}, {'after': None}, {'head_commit': 'bad'},
                       {'head_commit': {'message': {'password': 'unsafe'}}}]:
            assert _push(client, source, payload=_PUSH | broken).status_code == 422
        assert not _records(client)


def test_concurrent_push_and_replay(serve, tmp_path):
    """并发、换投递编号重投只处理一次；同号不同实例、同仓库不同迁移独立处理。"""
    with serve() as client:
        _login(client, tmp_path)
        source = _create(client)
        second = _create(client, '另一个实例', 'fictional-source-beta')

        def report(_):
            """忽略序号，向同一实例重投，返回确认回执，HTTP 错误透传。"""
            return _push(client, source).raise_for_status().json()

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(report, range(8)))
        assert len({r['trace_id'] for r in results}) == 1
        assert sum(not r['duplicate'] for r in results) == 1
        # 仓库改名不改变其 ID；请求编号不可用作事件标识。
        renamed = _PUSH | {'repository': _PUSH['repository'] | {'full_name': 'lab/renamed'}}
        replay = _push(client, source, payload=renamed).raise_for_status().json()
        assert replay == {'trace_id': results[0]['trace_id'], 'duplicate': True}
        _push(client, second, 'fictional-source-beta').raise_for_status()
        delivery = {'X-Gitea-Delivery': str(uuid4())}
        for change in [{'before': 'b' * 40, 'after': 'c' * 40}, {'before': 'd' * 40},
                       {'ref': 'refs/heads/main'}, {'ref': 'refs/tags/main', 'head_commit': None}]:
            _push(client, source, payload=_PUSH | change, headers=delivery).raise_for_status()
        records = _records(client)
        assert len(records) == len({r['trace_id'] for r in records}) == 6
        assert len({r['event_id'] for r in records}) == 5
        assert records[0]['branch'] is None
        assert records[-1]['duplicates'] == 8


def test_push_survives_crash(serve, tmp_path):
    """收到确认立即强制中断，重启后能看到处理结果，换编号重投仍关联原记录。"""
    with serve(crash=True) as client:
        _login(client, tmp_path)
        source = _create(client)
        # 收到成功状态行就立即退出，避免等待客户端解析时错过待处理窗口。
        raw = json.dumps(_PUSH).encode()
        signature = hmac.new(_SECRET.encode(), raw, 'sha256').hexdigest()
        request = (f'POST /hooks/{source} HTTP/1.1\r\nHost: localhost\r\n'
                   'Content-Type: application/json\r\nX-Gitea-Event-Type: push\r\n'
                   f'X-Gitea-Signature: {signature}\r\nContent-Length: {len(raw)}\r\n\r\n')
        with socket.create_connection(('127.0.0.1', client.base_url.port), timeout=5) as connection:
            connection.sendall(request.encode() + raw)
            assert connection.recv(len(b'HTTP/1.1 202'), socket.MSG_WAITALL) == b'HTTP/1.1 202'
    with serve() as client:
        client.post('/api/login', json=_ACCOUNT).raise_for_status()
        [record] = _records(client)
        assert record['status'] == 'unmatched' and '未匹配' in record['reason']
        assert _push(client, source).json() == {'trace_id': record['trace_id'], 'duplicate': True}


def test_receive_storage_failure(serve, tmp_path):
    """业务目录不可写时不能确认接收或留下去重标记；恢复后可正常重投。"""
    with serve() as client:
        _login(client, tmp_path)
        source = _create(client)
        data = tmp_path / 'data'
        # 只阻止日志文件的创建，已存在的管理员与实例信息仍可读取。
        mode = data.stat().st_mode
        try:
            data.chmod(0o500)
            assert _push(client, source).status_code == 503
        finally:
            data.chmod(mode)
        assert not _records(client)
        # 入站返回可重试的 503 时，管理员仍能在独立日志中定位故障。
        error = client.get('/api/admin/logs/system').raise_for_status().json()[-1]
        assert f'POST /hooks/{source} · HTTP 503' in error['message']
        assert 'OperationalError' in error['message'] and _SECRET not in error['message']
        assert not _push(client, source).raise_for_status().json()['duplicate']


def test_source_form_and_records(serve, tmp_path):
    """手机宽度下验证接入说明、实例编辑及换密，原地址仍可上报并追踪。"""
    with serve() as client, sync_playwright() as playwright:
        _login(client, tmp_path)
        browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
        page = browser.new_page(viewport={'width': 390, 'height': 844},
                                permissions=['clipboard-read', 'clipboard-write'])
        origin = str(client.base_url).rstrip('/')
        page.goto(origin)
        page.get_by_label('管理员账号').fill(_ACCOUNT['username'])
        page.get_by_label('密码', exact=True).fill(_ACCOUNT['password'])
        page.get_by_role('button', name='登录', exact=True).click()
        page.get_by_role('link', name='事件源', exact=True).click(timeout=4000)
        setup = page.get_by_role('region', name='Gitea 事件源', exact=True)
        reference = setup.get_by_text('字段与示例', exact=True)
        example = setup.locator('pre')
        expect(reference).to_be_visible()
        expect(example).to_be_hidden()
        reference.click()
        for text in ('支持事件', '规则字段', '模板变量', 'gitea.pull_request.merged', 'data.head_commit.message'):
            expect(setup.get_by_text(text, exact=True)).to_be_visible()
        expect(example).to_be_visible()
        sample = json.loads(example.inner_text())
        assert sample['type'] == 'gitea.push' and sample['branch'] == 'main'
        assert sample['data']['ref'] == 'refs/heads/main'
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        assert client.get(_SOURCES).raise_for_status().json() == []
        for name, secret in [('研发', _SECRET), ('测试', 'fictional-source-beta')]:
            page.get_by_label('实例名称', exact=True).fill(name, timeout=4000)
            page.get_by_label('Webhook 密钥', exact=True).fill(secret)
            page.get_by_role('button', name='添加事件源').click()
            expect(page.get_by_role('heading', name=name, exact=True)).to_be_visible()
            expect(page.get_by_label('Webhook 密钥', exact=True)).to_have_value('')
            assert secret not in page.content()
        [one, two] = yaml.safe_load((tmp_path / 'config/gateway.yaml').read_text())['sources']
        assert one['name'] == '研发' and two['name'] == '测试'
        address = origin + '/hooks/' + one['id']
        card = page.get_by_role('article', name='研发')
        expect(card.get_by_text(address, exact=True)).to_be_visible()
        expect(card.get_by_text('application/json')).to_be_visible()
        card.get_by_role('button', name='停用').click()
        card.get_by_role('button', name='启用').click()
        card.get_by_role('button', name='编辑').click()
        editor = page.get_by_role('dialog', name='编辑事件源')
        name = editor.get_by_label('实例名称')
        expect(name).to_have_value('研发')
        expect(editor.get_by_label('Webhook 密钥', exact=True)).to_have_value('')
        visible = editor.get_by_role('textbox', name='当前 Webhook 密钥', exact=True)
        expect(visible).to_have_count(0)
        editor.get_by_role('button', name='查看当前凭据').click()
        expect(visible).to_have_value(_SECRET)
        editor.get_by_role('button', name='复制当前 Webhook 密钥').click()
        expect(editor.get_by_role('status')).to_have_text('已复制')
        assert page.evaluate('navigator.clipboard.readText()') == _SECRET
        # 模拟内网 HTTP 不提供 Clipboard API，仍应能用复制按钮取到原值。
        page.evaluate("async () => { await navigator.clipboard.writeText(''); Object.defineProperty(navigator, 'clipboard', {value: undefined, configurable: true}); }")
        editor.get_by_role('button', name='复制当前 Webhook 密钥').click()
        page.evaluate('delete navigator.clipboard')
        assert page.evaluate('navigator.clipboard.readText()') == _SECRET
        editor.get_by_role('button', name='隐藏当前凭据').click()
        expect(visible).to_have_count(0)
        editor.get_by_role('button', name='查看当前凭据').click()
        expect(visible).to_have_value(_SECRET)
        name.fill('未保存的名称')
        page.keyboard.press('Escape')
        expect(card.get_by_role('button', name='编辑')).to_be_focused()
        card.get_by_role('button', name='编辑').click()
        expect(visible).to_have_count(0)
        expect(name).to_have_value('研发')
        name.fill('   ')
        editor.get_by_role('button', name='保存事件源').click()
        expect(editor.get_by_role('alert')).to_have_text('请检查输入格式和长度')
        name.fill('  研发主站  ')
        editor.get_by_role('button', name='保存事件源').click()
        card = page.get_by_role('article', name='研发主站')
        expect(card.get_by_text('事件源已保存')).to_be_visible()
        expect(card.get_by_text(address, exact=True)).to_be_visible()
        receipt = _push(client, one['id']).raise_for_status().json()
        [renamed, unchanged] = client.get(_SOURCES).raise_for_status().json()
        assert renamed == one | {'name': '研发主站'} and unchanged == two
        assert client.get('/api/admin/audit').raise_for_status().json()[0]['action'] == 'source.update'
        card.get_by_role('button', name='编辑').click()
        new = 'fictional-ui-new'
        editor.get_by_label('Webhook 密钥').fill(new)
        editor.get_by_role('button', name='保存事件源').click()
        expect(card.get_by_text('事件源已保存')).to_be_visible()
        assert new not in page.content()
        assert _push(client, one['id']).status_code == 401
        _push(client, one['id'], new).raise_for_status()
        _records(client)
        page.get_by_role('link', name='事件记录', exact=True).click(timeout=4000)
        expect(page.get_by_label('实例名称', exact=True)).to_have_count(0)
        page.get_by_role('button', name='刷新事件').click()
        expect(page.get_by_text('lab/game', exact=True)).to_be_visible()
        page.get_by_role('button', name='查看详情：').click()
        expect(page.get_by_text(receipt['trace_id'], exact=True)).to_be_visible()
        expect(page.get_by_text('未匹配任何路由规则', exact=True)).to_be_visible()
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        browser.close()
