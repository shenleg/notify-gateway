"""通过管理 HTTP 入口、宿主配置和受控接收端验证独立的出站 Webhook。"""

import json
import os
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import yaml
from playwright.sync_api import expect, sync_playwright

from gateway.delivery.webhook import send_once


CHANNELS = '/api/admin/channels'
ACCOUNT = {'username': 'tester', 'password': 'Only-fictitious-91'}


def _login(client, home):
    """用客户端和宿主目录完成接管及登录，保留会话；文件或请求失败直接抛出。"""
    token = (home / 'credentials/bootstrap').read_text().strip()
    client.post('/api/setup', json={**ACCOUNT, 'token': token}).raise_for_status()
    client.post('/api/login', json=ACCOUNT).raise_for_status()


@contextmanager
def _receiver(status=202, redirect=None, release=None, *, raw=False, reply=b'private-body'):
    """按状态码及 reply 响应，可重定向、延迟响应或用 raw 保留原始请求；提供地址和请求，网络异常透传。"""
    requests = []

    class Receiver(BaseHTTPRequestHandler):
        """处理本地测试请求并保留 HTTP 事实，解析失败直接中断连接。"""

        def do_POST(self):
            """记录一次请求并回送脱敏测试用的虚构敏感值；网络错误透传。"""
            data = self.rfile.read(int(self.headers['Content-Length']))
            requests.append((self.command, self.path, self.headers, data) if raw
                            else (self.path, self.headers, json.loads(data)))
            if release is not None:
                release.wait(10)  # 超过网关发送超时，让测试决定何时返回确认。
            code = status() if callable(status) else status
            if code is None:  # 已收到报文却未回复，不能断言发送失败。
                return
            self.send_response(code, 'private-reason')
            if redirect:
                self.send_header('Location', redirect)
            self.end_headers()
            self.wfile.write(reply)

        do_PUT = do_PATCH = do_POST

    with ThreadingHTTPServer(('127.0.0.1', 0), Receiver) as server:
        thread = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.05})  # 测试快速退出
        thread.start()
        try:
            yield f'http://127.0.0.1:{server.server_port}/receive', requests
        finally:
            server.shutdown()
            thread.join()


def _create(client, url, **changes):
    """用管理会话在 url 创建示例渠道并应用表单差异，返回实例 ID；HTTP 失败抛出。"""
    form = {'type': 'webhook', 'name': '研发', 'url': url, 'enabled': True, 'auth': 'none'}
    response = client.post(CHANNELS, json={**form, **changes})
    response.raise_for_status()
    return response.json()['id']


def test_explicit_target(serve, tmp_path):
    """不推断目标或接收任意地址；只给选中实例发送一条带其独立认证的标准 JSON。"""
    with _receiver() as (dev, first), _receiver() as (ops, second), serve() as client:
        endpoint = CHANNELS + '/test'
        assert client.post(endpoint, json={}).status_code == 401
        _login(client, tmp_path)
        _create(client, dev, auth='bearer', token='example-dev')
        target = _create(client, ops, name='运维', auth='bearer', token='example-ops')
        disabled = _create(client, dev, name='停用', enabled=False)
        for body in [{}, {'channel_id': 'unknown'}, {'channel_id': disabled},
                     {'channel_id': target, 'url': dev}]:
            assert 400 <= client.post(endpoint, json=body).status_code < 500
        assert not first and not second
        result = client.post(endpoint, json={'channel_id': target})
        assert result.json()['status'] == 'success' and result.json()['http_status'] == 202
        assert not first and len(second) == 1
        path, headers, data = second[0]
        assert path == '/receive' and headers['Content-Type'] == 'application/json'
        assert headers['Authorization'] == 'Bearer example-ops'
        assert data['message'] == '通知网关测试消息'
        assert data['delivery_id'] and data['notification_id']
        assert set(data) == {'message', 'notification_id', 'delivery_id'}
        audit = client.get('/api/admin/audit').json()[0]
        assert audit['action'] == 'channel_test' and audit['success']
        # 接入事件记录后，渠道测试仍只能留下测试和审计记录。
        assert client.get('/api/admin/events').raise_for_status().json() == []
        assert client.get('/api/admin/deliveries').raise_for_status().json() == []
        assert 'private-' not in result.text and 'example-ops' not in result.text


def test_rejected_and_redirected_attempts(serve, tmp_path):
    """无论拒绝还是重定向都不追发，不把远端内容写入可追溯的测试记录或审计。"""
    with _receiver() as (other, untouched), serve() as client:
        _login(client, tmp_path)
        for code, expected in [(307, 'permanent'), (400, 'permanent'), (429, 'temporary'),
                               (503, 'temporary')]:
            with _receiver(code, other) as (url, received):
                target = _create(client, url, name=f'测试 {code}', auth='bearer', token='sample-token')
                result = client.post(CHANNELS + '/test', json={'channel_id': target})
                assert result.json()['status'] == expected and result.json()['http_status'] == code
                assert len(received) == 1 and not untouched
                assert 'private-' not in result.text and 'sample-token' not in result.text
        audit = client.get('/api/admin/audit').json()[0]
        assert audit['action'] == 'channel_test' and not audit['success']
    with serve() as client:
        client.post('/api/login', json=ACCOUNT).raise_for_status()
        history = client.get(CHANNELS + '/tests')
        assert [row['http_status'] for row in history.json()] == [503, 429, 400, 307]
        assert history.json()[0]['channel_id'] == target and history.json()[0]['time']
        logs = history.text + client.get('/api/admin/audit').text + (tmp_path / 'logs/system.log').read_text()
        assert 'private-' not in logs and 'sample-token' not in logs


def test_reject_unsafe_config(serve, tmp_path):
    """禁止在普通 URL 里夹带认证信息，不接受非 HTTP、畸形地址或头部换行。"""
    with serve() as client:
        _login(client, tmp_path)
        form = {'type': 'webhook', 'name': '测试', 'url': 'https://hooks.example/receive',
                'enabled': True, 'auth': 'none'}
        invalid = ['file:///etc/sample', 'http://', 'https://hooks.example:70000',
                   'https://user:secret@hooks.example', 'https://hooks.example?token=secret',
                   'https://hooks.example#secret', 'https://hooks.example/\r\nsecret',
                   'http://hooks.example\\@other.example', 'http://{{event.host}}/receive']
        for changes in [{'url': value} for value in invalid] + [
                {'auth': 'bearer', 'token': 'secret\r\nX-X: test'}, {'auth': 'bearer'}, {'token': 'secret'}]:
            result = client.post(CHANNELS, json={**form, **changes})
            assert result.status_code == 422 and 'secret' not in result.text
        assert client.get(CHANNELS).json() == []


def test_edit_and_rotate(serve, tmp_path):
    """编辑、禁用与轮换不影响另一实例；更换地址不能自动把旧令牌转发到新地址。"""
    with _receiver() as (dev, first), _receiver() as (ops, second), serve() as client:
        _login(client, tmp_path)
        channel_id = _create(client, dev, auth='bearer', token='old-credential')
        other_id = _create(client, ops, name='运维')
        path = f'{CHANNELS}/{channel_id}'
        form = {'type': 'webhook', 'name': '研发', 'url': dev, 'enabled': False, 'auth': 'bearer'}
        client.put(path, json=form).raise_for_status()
        assert client.get('/api/admin/audit').json()[0]['action'] == 'channel_update'
        assert client.post(CHANNELS + '/test', json={'channel_id': channel_id}).status_code == 422
        form['enabled'] = True
        assert client.put(path, json={**form, 'url': ops}).status_code == 422
        for changes in [{}, {'token': 'new-credential'}]:
            client.put(path, json={**form, **changes}).raise_for_status()
            client.post(CHANNELS + '/test', json={'channel_id': channel_id}).raise_for_status()
        assert [r[1]['Authorization'] for r in first] == ['Bearer old-credential', 'Bearer new-credential']
        client.post(CHANNELS + '/test', json={'channel_id': other_id}).raise_for_status()
        assert len(second) == 1 and 'Authorization' not in second[0][1]
        client.put(path, json={**form, 'auth': 'none'}).raise_for_status()
        assert client.put(path, json=form).status_code == 422
        config = (tmp_path / 'config/gateway.yaml').read_text()
        assert yaml.safe_load(config)['channels'] == client.get(CHANNELS).json()
        assert 'credential' not in config


def test_single_attempt_contract():
    """正式调用方指定的标识和正文原样到达；收件后断连与无法建连分别归类，均不重试。"""
    with _receiver(status=None) as (url, received):
        task = dict(address=url, token=None, message='发布完成', notification_id='n-one', delivery_id='d-one')
        result = send_once(**task)
        assert result.status == 'unknown' and result.http_status is None
        assert len(received) == 1 and received[0][2] == {
            'notification_id': 'n-one', 'delivery_id': 'd-one', 'message': '发布完成'}
    assert send_once(**task).status == 'connection_error'


def test_browser_channel_form(serve, tmp_path):
    """窄屏表单保存到 YAML，目标不预选；发送后显示脱敏结果，编辑时不回填凭据。"""
    with _receiver() as (url, received), serve() as client, sync_playwright() as playwright:
        _login(client, tmp_path)
        browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
        page = browser.new_page(viewport={'width': 390, 'height': 844})
        page.goto(str(client.base_url))
        page.get_by_label('管理员账号').fill(ACCOUNT['username'])
        page.get_by_label('密码', exact=True).fill(ACCOUNT['password'])
        page.get_by_role('button', name='登录', exact=True).click()
        page.get_by_role('link', name='投递渠道', exact=True).click(timeout=4000)
        page.get_by_role('button', name='新增 Webhook').click(timeout=4000)
        page.get_by_label('渠道名称').fill('运维机器人')
        page.get_by_label('接收地址').fill(url)
        page.get_by_label('认证方式').select_option('bearer')
        page.get_by_label('Bearer 令牌').fill('sample-secret')
        page.get_by_label('启用渠道').check()
        page.get_by_role('button', name='保存渠道').click()
        send = page.get_by_role('button', name='发送测试消息')
        expect(send).to_be_disabled()
        page.get_by_label('测试目标').select_option(label=f'运维机器人 · {url}')
        config = (tmp_path / 'config/gateway.yaml').read_text()
        stored = yaml.safe_load(config)['channels'][0]
        assert stored['name'] == '运维机器人' and stored['url'] == url and stored['enabled']
        assert 'sample-secret' not in config and not received
        send.click()
        expect(page.get_by_text('发送成功 · HTTP 202')).to_be_visible()
        assert len(received) == 1 and received[0][1]['Authorization'] == 'Bearer sample-secret'
        page.get_by_role('button', name='编辑运维机器人').click()
        expect(page.get_by_label('Bearer 令牌')).to_have_value('')
        assert 'private-' not in page.content() and 'sample-secret' not in page.content()
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        browser.close()


def test_independent_channels(serve, tmp_path):
    """不同实例独立启停，凭据不进普通配置、管理响应或审计；重启保留设置。"""
    first = {'name': '研发', 'url': 'https://hooks.example/dev', 'enabled': False,
             'type': 'webhook', 'auth': 'bearer'}
    second = {**first, 'name': '运维', 'url': 'https://hooks.example/ops', 'enabled': True}
    with serve() as client:
        assert client.get(CHANNELS).status_code == 401
        _login(client, tmp_path)
        saved = []
        for form, token in [(first, 'example-dev'), (second, 'example-ops')]:
            response = client.post(CHANNELS, json={**form, 'token': token})
            assert response.status_code == 201 and token not in response.text
            saved.append({**form, 'id': response.json()['id']})
        assert saved[0]['id'] != saved[1]['id']
        assert client.get(CHANNELS).json() == saved
        assert yaml.safe_load((tmp_path / 'config/gateway.yaml').read_text())['channels'] == saved
        audit = client.get('/api/admin/audit')
        assert [row['action'] for row in audit.json()[:2]] == ['channel_create', 'channel_create']
        assert 'example-dev' not in audit.text and 'example-ops' not in audit.text
    with serve() as client:
        client.post('/api/login', json=ACCOUNT).raise_for_status()
        assert client.get(CHANNELS).json() == saved
