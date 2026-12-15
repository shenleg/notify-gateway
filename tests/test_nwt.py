"""经隔离网关及 loopback nwtweb 契约端验证内网通管理操作。"""

import json
import os
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

from playwright.sync_api import expect, sync_playwright

from test_channels import ACCOUNT, CHANNELS, _login


NWT = f'{CHANNELS}/nwt'
TOKEN = 'synthetic-bearer-key'


@contextmanager
def _native(respond):
    """在 loopback 上按 respond(method, path) 应答，产出 origin 和实收请求；I/O 异常透传。"""
    requests = []

    class Native(BaseHTTPRequestHandler):
        """记录实收 HTTP 事实并返回指定的合成 nwtweb 响应。"""

        def do_GET(self):
            """记录读取请求并应答；回调及 I/O 异常直接抛出。"""
            self.do_POST()

        def do_POST(self):
            """记录方法、路径、头和 JSON 请求体；回调及 I/O 异常直接抛出。"""
            length = int(self.headers.get('Content-Length', 0))
            body = json.loads(self.rfile.read(length)) if length else None
            requests.append((self.command, self.path, dict(self.headers), body))
            answer = respond(self.command, self.path)
            if answer is None:
                return  # 已收到请求但关闭连接，模拟网关无法确认响应。
            status, payload, *headers = answer
            data = json.dumps(payload).encode()
            self.send_response(status)
            for key, value in headers[0].items() if headers else ():
                self.send_header(key, value)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with ThreadingHTTPServer(('127.0.0.1', 0), Native) as server:
        thread = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.05})  # 加速本地测试退出
        thread.start()
        try:
            yield f'http://127.0.0.1:{server.server_port}', requests
        finally:
            server.shutdown()
            thread.join()


def _add(client, url, **changes):
    """保存指定 url 的合成内网通实例并返回实例 ID；非成功响应抛出 HTTP 错误。"""
    return client.post(NWT, json={
        'type': 'nwt', 'name': '合成内网通', 'url': url, 'enabled': False,
        'auth': 'bearer', 'token': TOKEN,
    } | changes).raise_for_status().json()['id']


def test_read_only_health_from_saved_instance(serve, tmp_path):
    """只读健康使用受保护的实例配置；ready 不表示有人在线或消息已送达。"""
    ready = {'status': 'ready', 'phase': 'online', 'online_contacts': 0,
             'contacts_count': 0, 'groups_count': 0, 'own_user_id': 'private-identity',
             'name': 'private-host-name', 'discovery_mode': 'subnet', 'error': ''}
    with _native(lambda method, path: (200, ready)) as (url, requests), serve() as client:
        assert client.post(f'{NWT}/unowned/health').status_code in (401, 403)
        _login(client, tmp_path)
        channel_id = _add(client, url)
        assert requests == []
        assert client.post(f'{NWT}/{channel_id}/health', json={'url': 'http://override.invalid'}).status_code == 422
        result = client.post(f'{NWT}/{channel_id}/health').raise_for_status().json()
        assert result['status'] == 'ready' and result['online_contacts'] == 0
        assert 'private-' not in json.dumps(result) and TOKEN not in json.dumps(result)
        assert [(method, path, headers['Authorization'], body) for method, path, headers, body in requests] == [
            ('GET', '/health', f'Bearer {TOKEN}', None),
        ]
        assert client.get(CHANNELS).json() == [{
            'id': channel_id, 'type': 'nwt', 'name': '合成内网通', 'url': url, 'enabled': False, 'auth': 'bearer',
        }]
        for path in ('/api/admin/config', '/api/admin/config/export'):
            assert TOKEN not in client.get(path).raise_for_status().text
        assert {'nwt.create', 'nwt.health'} <= {row['action'] for row in client.get('/api/admin/audit').json()}


def _user_ack(**changes):
    """提供文档中扁平的单聊响应，允许覆盖字段；不执行 I/O 或抛出业务异常。"""
    return {'request_id': '00112233445566778899aabbccddeeff', 'command': 1004,
            'message_id': '1', 'submitted': True, 'transport_acknowledged': True,
            'business_acknowledged': False, 'receipt_received': False, 'delivery': 'unknown'} | changes


def test_single_test_send_preserves_explicit_raw_target_and_utf8_limit(serve, tmp_path):
    """未选目标、停用或超限不发；4096 UTF-8 字节原样提交，ACK 不充当送达。"""
    text = '中' * 1364 + '\n🌱'  # 此例 4097 字节，少一个中文字后以两个 ASCII 补足边界。
    at_limit = '中' * 1363 + '\n🌱ab'
    target = {'kind': 'user', 'target_id': 'Synthetic-Raw-ID', 'text': at_limit}
    with _native(lambda method, path: (200, _user_ack())) as (url, requests), serve() as client:
        _login(client, tmp_path)
        cid = _add(client, url)
        send = f'{NWT}/{cid}/test'
        assert client.post(send, json=target).status_code == 422
        channel = client.get(CHANNELS).json()[0]
        client.put(f'{NWT}/{cid}', json={k: v for k, v in channel.items() if k != 'id'} | {
            'enabled': True,
        }).raise_for_status()
        assert client.post(f'{CHANNELS}/test', json={'channel_id': cid}).status_code == 422
        for bad in ({'kind': 'user', 'text': '消息'}, target | {'target_id': ' '}, target | {'text': text},
                    target | {'text': ''}, target | {'text': '\ud800'}, target | {'kind': 'name'},
                    target | {'url': 'http://override.invalid'}, target | {'request_id': 'caller-id'}):
            assert client.post(send, content=json.dumps(bad), headers={'Content-Type': 'application/json'}).status_code == 422
        assert requests == []
        result = client.post(send, json=target).raise_for_status().json()
        assert result['status'] == 'transport_acknowledged' and result['delivery'] == 'unknown'
        assert result['submission'] == 'all' and result['transport_acknowledged'] is True
        assert result['business_acknowledged'] is False and result['receipt_received'] is False
        [(method, path, headers, body)] = requests
        assert (method, path, headers['Content-Type'], body) == (
            'POST', '/send/user', 'application/json', {'user_id': target['target_id'], 'text': at_limit},
        )
        records = client.get(f'{NWT}/checks').raise_for_status().json()
        assert records[0]['id'] == result['id'] and records[0]['result']['status'] == result['status']
        assert records[0]['kind'] == 'user' and target['target_id'] not in json.dumps(records)
        assert any(row['action'] == 'nwt.test_send' for row in client.get('/api/admin/audit').json())


def _member(*, skipped=False, submitted=True, acknowledged=True, error=''):
    """生成固定契约下的合成成员结果；错误和身份专用于验证脱敏，无异常。"""
    return {'user_id': 'private-member', 'peer_index': 17, 'skipped': skipped, 'submitted': submitted,
            'transport_acknowledged': acknowledged, 'error': error}


def test_group_reports_partial_and_preserves_submit_facts_on_502(serve, tmp_path):
    """HTTP 200 有跳过或 502 有失败路由均不是整群确认，保留分路证据且不重提。"""
    first = _member()
    bad = _member(submitted=False, acknowledged=False, error=f'private-error {TOKEN}')
    skipped = bad | {'skipped': True, 'peer_index': 0}
    group = _user_ack(command=3011, transport_acknowledged=False)
    answers = iter([(200, group | {'recipients': [first, skipped]}),
                    (502, group | {'recipients': [first, bad], 'error': 'private-upstream-error'}),
                    (200, group | {'transport_acknowledged': True, 'recipients': [first, first]}),
                    (502, group | {'submitted': False, 'message_id': '', 'recipients': [skipped, skipped],
                                   'error': 'private-no-routes'}),
                    (502, group | {'recipients': [_member(acknowledged=False, error='private-timeout')],
                                   'error': 'private-no-ack'})])
    with _native(lambda method, path: next(answers)) as (url, requests), serve() as client:
        _login(client, tmp_path)
        cid = _add(client, url, enabled=True)
        payload = {'kind': 'group', 'target_id': 'private-group', 'text': 'private-message'}
        results = [client.post(f'{NWT}/{cid}/test', json=payload).raise_for_status().json() for _ in range(5)]
        assert [(r['status'], r['submission'], r['delivery']) for r in results] == [
            ('partial', 'some', 'unknown'), ('partial', 'some', 'unknown'),
            ('transport_acknowledged', 'all', 'unknown'), ('temporary', 'none', 'unknown'),
            ('unknown', 'all', 'unknown'),
        ]
        assert [r['transport_acknowledged'] for r in results] == [False, False, True, False, False]
        assert results[0]['request_id'] == group['request_id']
        assert [(r['skipped'], r['submitted'], r['transport_acknowledged'], r['has_error'])
                for r in results[0]['recipients']] == [(False, True, True, False), (True, False, False, True)]
        assert results[1]['recipients'][1] == {'skipped': False, 'submitted': False,
                                              'transport_acknowledged': False, 'has_error': True}
        assert all(r['business_acknowledged'] is False and r['receipt_received'] is False for r in results)
        assert [(method, path, body) for method, path, _, body in requests] == [
            ('POST', '/send/group', {'group_id': payload['target_id'], 'text': payload['text']}),
        ] * 5
        for path in (f'{NWT}/checks', '/api/admin/audit', '/api/admin/logs/access'):
            safe = client.get(path).raise_for_status().text
            assert 'private-' not in safe and TOKEN not in safe


def test_failure_classes_prefer_received_submit_evidence(serve, tmp_path):
    """区分业务拒绝、暂未受理与提交结果不明，且不把非 2xx 的已提交证据抹掉。"""
    fault = {'error': f'private-body {TOKEN}'}
    accepted = _user_ack(transport_acknowledged=False, **fault)
    rejected_before_acceptance = accepted | {'submitted': False, 'message_id': ''}
    answers = iter([(404, fault), (401, fault), (503, fault), (408, rejected_before_acceptance),
                    (503, rejected_before_acceptance | {'command': 3011}), (502, accepted),
                    (500, _user_ack(**fault)), (502, fault), None, (200, {'success': True}),
                    (200, _user_ack(command=3011, recipients=[_member(skipped=True, submitted=False,
                                                                     acknowledged=False, error='private-offline')])),
                    (502, accepted | {'command': 3011})])
    with _native(lambda m, p: (503, {'status': 'unavailable', 'phase': 'offline', 'online_contacts': 0,
                                    'contacts_count': 1, 'groups_count': 0} | fault)
                 if m == 'GET' else next(answers)) as (url, requests), serve() as client:
        _login(client, tmp_path)
        cid = _add(client, url, enabled=True)
        health = client.post(f'{NWT}/{cid}/health').raise_for_status().json()
        assert (health['status'], health['phase'], health['http_status']) == ('unavailable', 'offline', 503)
        actual = []
        kinds = ['user'] * 4 + ['group'] + ['user'] * 5 + ['group', 'group']
        for kind in kinds:
            result = client.post(f'{NWT}/{cid}/test', json={
                'kind': kind, 'target_id': 'synthetic-id', 'text': '合成消息',
            }).raise_for_status().json()
            actual.append((result['status'], result['submission'], result['http_status'],
                           result['transport_acknowledged']))
            if len(actual) == len(kinds):
                assert result['submitted'] is True  # 只有群顶层事实仍能证明至少一路已提交。
        assert actual == [
            ('rejected', 'none', 404, None), ('rejected', 'none', 401, None), ('temporary', 'none', 503, None),
            ('temporary', 'none', 408, False), ('temporary', 'none', 503, False), ('unknown', 'all', 502, False),
            ('unknown', 'all', 500, True), ('unknown', 'unknown', 502, None), ('unknown', 'unknown', None, None),
            ('unknown', 'unknown', 200, None), ('unknown', 'unknown', 200, None), ('unknown', 'unknown', 502, False),
        ]
        assert len(requests) == len(kinds) + 1
        assert 'private-' not in client.get(f'{NWT}/checks').text


def test_redirect_blocked_for_health_and_send(serve, tmp_path):
    """禁止健康与发送跳转，不能泄露 Bearer 或把跳转视为明确未提交。"""
    with _native(lambda m, p: (200, {})) as (other, followed), _native(
        lambda m, p: (307, {'error': f'private-redirect {TOKEN}'}, {'Location': other + '/private-location'})
    ) as (url, requests), serve() as client:
        _login(client, tmp_path)
        cid = _add(client, url, enabled=True)
        assert client.post(f'{NWT}/{cid}/health').raise_for_status().json()['status'] == 'rejected'
        result = client.post(f'{NWT}/{cid}/test', json={
            'kind': 'user', 'target_id': 'synthetic-user', 'text': '合成正文',
        }).raise_for_status().json()
        assert (result['status'], result['submission'], result['http_status']) == ('rejected', 'unknown', 307)
        assert len(requests) == 2 and followed == []
        assert 'private-' not in client.get(f'{NWT}/checks').text


def test_credentials_are_rotatable_but_cannot_follow_yaml_readdressing(serve, tmp_path):
    """凭据绑定实例地址，换址需新凭据，进程重启只用最近一次轮换后的令牌。"""
    ready = {'status': 'ready', 'phase': 'online', 'online_contacts': 0, 'contacts_count': 0, 'groups_count': 0}
    with _native(lambda m, p: (200, ready)) as (url, requests), _native(lambda m, p: (200, ready)) as (other, moved):
        with serve() as client:
            _login(client, tmp_path)
            for bad in (f'{url}/send/user', f'{url}?private-secret', f'{url}#private-secret',
                        'http://[::1]private-host', 'http://[::1]private-host:8788',
                        url.replace('://', '://private-user:private-secret@')):
                res = client.post(NWT, json={'type': 'nwt', 'name': '合成', 'url': bad, 'enabled': False,
                                             'auth': 'bearer', 'token': TOKEN})
                assert res.status_code == 422 and 'private-' not in res.text and TOKEN not in res.text
            cid = _add(client, url)
            form = {k: v for k, v in client.get(CHANNELS).json()[0].items() if k != 'id'}
            health = f'{NWT}/{cid}/health'
            client.post(health).raise_for_status()
            client.put(f'{NWT}/{cid}', json=form | {'token': 'synthetic-rotated-key'}).raise_for_status()
            client.post(health).raise_for_status()
            assert client.put(f'{NWT}/{cid}', json=form | {'url': other}).status_code == 422
            config = tmp_path / 'config/gateway.yaml'
            config.write_text(config.read_text().replace(url, other))
            assert client.get(CHANNELS).raise_for_status().json()[0]['url'] == url
            client.post(health).raise_for_status()
            assert moved == []
            assert [req[2]['Authorization'] for req in requests] == [
                f'Bearer {TOKEN}', 'Bearer synthetic-rotated-key', 'Bearer synthetic-rotated-key',
            ]
            client.put(f'{NWT}/{cid}', json=form | {'url': other, 'token': 'synthetic-new-endpoint'}).raise_for_status()
            assert 'synthetic-' not in config.read_text()
            assert 'synthetic-' not in client.get('/api/admin/config/export').raise_for_status().text
        with serve() as client:
            client.post('/api/login', json=ACCOUNT).raise_for_status()
            assert client.post(health).raise_for_status().json()['status'] == 'ready'
            assert len(moved) == 1 and moved[0][2]['Authorization'] == 'Bearer synthetic-new-endpoint'
            assert any(row['action'] == 'nwt.rotate_token' for row in client.get('/api/admin/audit').json())


def test_browser_nwt_configuration_and_explicit_checks(serve, tmp_path):
    """通过 Chromium 新建、探测、轮换并测试单聊和群聊；页面不冒充送达。"""
    ready = {'status': 'ready', 'phase': 'online', 'online_contacts': 0, 'contacts_count': 0, 'groups_count': 0}
    group = _user_ack(command=3011, transport_acknowledged=False, recipients=[
        _member(), _member(skipped=True, submitted=False, acknowledged=False, error=f'private-peer {TOKEN}'),
    ])
    with _native(lambda m, p: (200, {'/health': ready, '/send/user': _user_ack(), '/send/group': group}[p])) as (
        url, requests
    ), serve() as client, sync_playwright() as playwright:
        _login(client, tmp_path)
        browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
        page = browser.new_page()
        page.goto(str(client.base_url))
        page.get_by_label('管理员账号').fill(ACCOUNT['username'])
        page.get_by_label('密码', exact=True).fill(ACCOUNT['password'])
        page.get_by_role('button', name='登录', exact=True).click()
        page.get_by_role('link', name='投递渠道', exact=True).click()
        page.get_by_role('button', name='内网通', exact=True).click(timeout=4000)
        page.get_by_role('button', name='新增内网通').click()
        page.get_by_label('渠道名称').fill('合成内网通')
        page.get_by_label('服务地址').fill(url)
        page.get_by_label('Bearer 令牌').fill(TOKEN)
        page.get_by_label('启用渠道').check()
        page.get_by_role('button', name='保存渠道').click()
        page.get_by_role('button', name='检查连接').click()
        expect(page.get_by_text('内网通后台已就绪，不代表消息已送达', exact=False)).to_be_visible()
        assert [req[:2] for req in requests] == [('GET', '/health')]
        page.get_by_role('button', name='编辑合成内网通').click()
        expect(page.get_by_label('Bearer 令牌')).to_have_value('')
        page.get_by_label('Bearer 令牌').fill('synthetic-browser-rotation')
        page.get_by_role('button', name='保存渠道').click()
        page.get_by_label('测试实例').select_option(label='合成内网通')
        send = page.get_by_role('button', name='发送测试消息')
        expect(send).to_be_disabled()
        page.get_by_label('目标类型').select_option('user')
        page.get_by_label('原始目标 ID').fill('synthetic-user')
        page.get_by_label('测试正文').fill('合成单聊')
        send.click()
        expect(page.get_by_text('单聊传输已确认，实际送达未验证', exact=False)).to_be_visible()
        page.get_by_label('目标类型').select_option('group')
        expect(page.get_by_label('原始目标 ID')).to_have_value('')
        page.get_by_label('原始目标 ID').fill('synthetic-group')
        page.get_by_label('测试正文').fill('合成群聊')
        send.click()
        expect(page.get_by_text('群聊仅部分成员提交或传输确认', exact=False)).to_be_visible()
        expect(page.get_by_text('2 名成员：1 提交、1 传输确认、1 跳过', exact=False)).to_be_visible()
        assert [(m, p, h['Authorization'], data) for m, p, h, data in requests] == [
            ('GET', '/health', f'Bearer {TOKEN}', None),
            ('POST', '/send/user', 'Bearer synthetic-browser-rotation', {'user_id': 'synthetic-user', 'text': '合成单聊'}),
            ('POST', '/send/group', 'Bearer synthetic-browser-rotation', {'group_id': 'synthetic-group', 'text': '合成群聊'}),
        ]
        assert TOKEN not in page.content() and 'private-peer' not in page.content()
        browser.close()
