"""经管理接口、正式事件和浏览器验证通用出站 Webhook 协议。"""

import base64
import hmac
import json
import os
from urllib.parse import parse_qs

import yaml
from playwright.sync_api import expect, sync_playwright

from test_channels import ACCOUNT, CHANNELS, _create, _login, _receiver
from test_delivery import _MAIN, _RULE, _wait_task
from test_sources import _create as _source, _push


def test_custom_json_business_refusal(serve, tmp_path):
    """测试发送使用定制方法和 JSON，200 业务拒绝不显示远端文本。"""
    reply = b'{"result":{"ok":false},"reason":"private-response"}'
    with _receiver(200, raw=True, reply=reply) as (url, requests), serve() as client:
        _login(client, tmp_path)
        channel = _create(client, url, protocol={
            'method': 'PATCH', 'headers': {'X-Protocol': 'robot-v1'}, 'timeout_seconds': 2,
            'body_template': '{"text":"{{ message }}", "version":1}',
            'success': {'field': 'result.ok', 'value': True},
        })
        result = client.post(CHANNELS + '/test', json={'channel_id': channel}).raise_for_status().json()
        assert result == {'status': 'permanent', 'detail': '接收端业务判定未通过', 'http_status': 200}
        [(method, path, headers, body)] = requests
        assert (method, path) == ('PATCH', '/receive')
        assert headers['X-Protocol'] == 'robot-v1' and headers['Content-Type'] == 'application/json'
        assert json.loads(body) == {'text': '通知网关测试消息', 'version': 1}
        assert headers['X-Delivery-ID'] and headers['X-Notification-ID']
        history = client.get(CHANNELS + '/tests').raise_for_status()
        assert history.json()[0]['detail'] == result['detail'] and 'private-' not in history.text
        audit = client.get('/api/admin/audit').raise_for_status().json()[0]
        assert audit['action'] == 'channel_test' and not audit['success']


def test_form_basic_signature_and_formal_event(serve, tmp_path):
    """正式发送只把映射业务事实写入表单，认证和签名来自独立凭据，判定与测试发送一致。"""
    reply = b'{"ok":false,"detail":"sample-password"}'
    with _receiver(200, raw=True, reply=reply) as (url, requests), serve() as client:
        _login(client, tmp_path)
        source = _source(client)
        channel = _create(client, url, auth='basic', username='robot', password='sample-password',
                          signing_secret='sample-signing', protocol={
            'method': 'PUT', 'body_format': 'form', 'signature_header': 'X-Body-Digest',
            'body_template': json.dumps({'text': '{{ message }}',
                                         'repo': '{{ event.repository | default("demo") }}',
                                         'note': '{{ data.head_commit.message | default("demo") }}'}),
            'success': {'field': 'ok', 'value': True},
        })
        form = {'enabled': True, 'source_id': source, 'repository': 'lab/game', 'branch': 'main',
                'channel_id': channel}
        client.put(_RULE, json=form).raise_for_status()
        note = 'a&url=https://other.example&auth=rewrite "\n通知'
        payload = _MAIN | {'url': 'http://elsewhere.invalid', 'authorization': 'raw-secret',
                           'head_commit': {'message': note}}
        trace = _push(client, source, payload=payload).raise_for_status().json()['trace_id']
        task = _wait_task(client, trace, 'permanent')
        tested = client.post(CHANNELS + '/test', json={'channel_id': channel}).raise_for_status().json()
        [attempt] = task['attempts']
        assert tested == {key: attempt[key] for key in ('status', 'detail', 'http_status')}
        assert len(requests) == 2
        method, path, headers, body = requests[0]
        assert (method, path) == ('PUT', '/receive')
        assert headers['Content-Type'] == 'application/x-www-form-urlencoded'
        assert headers['Authorization'] == 'Basic ' + base64.b64encode(b'robot:sample-password').decode()
        assert headers['X-Body-Digest'] == hmac.digest(b'sample-signing', body, 'sha256').hex()
        assert headers['X-Delivery-ID'] == task['delivery_id']
        assert parse_qs(body.decode()) == {'text': [task['message']], 'repo': ['lab/game'], 'note': [note]}
        visible = (tmp_path / 'config/gateway.yaml').read_text() + str(task) + str(tested)
        for secret in ('sample-password', 'sample-signing', 'raw-secret', 'elsewhere.invalid'):
            assert secret not in visible


def test_protocol_in_browser(serve, tmp_path):
    """浏览器配置纯文本、自定义认证及成功条件，实收字节和失败记录一致。"""
    with _receiver(200, raw=True, reply=b'{"accepted":1,"error":"fake-browser-key"}') as (url, received), \
            serve() as client, sync_playwright() as playwright:
        _login(client, tmp_path)
        browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
        page = browser.new_page(viewport={'width': 390, 'height': 844})
        page.goto(str(client.base_url))
        page.get_by_label('管理员账号').fill(ACCOUNT['username'])
        page.get_by_label('密码', exact=True).fill(ACCOUNT['password'])
        page.get_by_role('button', name='登录', exact=True).click()
        page.get_by_role('link', name='投递渠道', exact=True).click()
        page.get_by_role('button', name='新增 Webhook').click()
        page.get_by_label('渠道名称').fill('构建通知')
        page.get_by_label('接收地址').fill(url)
        page.get_by_label('认证方式').select_option('header')
        page.get_by_label('认证头名称').fill('X-Robot-Key')
        page.get_by_label('认证头凭据').fill('fake-browser-key')
        page.get_by_text('请求协议', exact=True).click()
        page.get_by_label('请求方法').select_option('PATCH')
        page.get_by_label('请求体格式').select_option('text')
        page.get_by_label('超时（秒）').fill('2')
        page.get_by_label('普通请求头').fill('{"X-Robot-Mode":"build"}')
        page.get_by_label('请求体模板').fill('{{ event.type }}: {{ message }}')
        page.get_by_label('成功字段路径').fill('accepted')
        page.get_by_label('成功值（JSON）').fill('true')
        page.get_by_label('启用渠道').check()
        page.get_by_role('button', name='保存渠道').click()
        send = page.get_by_role('button', name='发送测试消息')
        expect(send).to_be_disabled()
        page.get_by_label('测试目标').select_option(label=f'构建通知 · {url}')
        send.click()
        expect(page.get_by_text('接收端业务判定未通过 · HTTP 200')).to_be_visible()
        [(method, path, headers, body)] = received
        assert (method, path) == ('PATCH', '/receive')
        assert headers['X-Robot-Key'] == 'fake-browser-key' and headers['X-Robot-Mode'] == 'build'
        assert headers['Content-Type'] == 'text/plain; charset=utf-8'
        assert body.decode() == 'gateway.test: 通知网关测试消息'
        config = (tmp_path / 'config/gateway.yaml').read_text()
        assert yaml.safe_load(config)['channels'] == client.get(CHANNELS).json()
        assert 'fake-browser-key' not in config + page.content()
        assert yaml.safe_load(config)['channels'][0]['protocol']['timeout_seconds'] == 2
        page.get_by_role('button', name='编辑构建通知').click()
        expect(page.get_by_label('认证头凭据')).to_have_value('')
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        if os.getenv('WEBHOOK_ACCEPTANCE_SCREENSHOT'):
            page.get_by_role('button', name='取消').click()
            page.screenshot(path=os.environ['WEBHOOK_ACCEPTANCE_SCREENSHOT'])
        browser.close()


def test_protocol_rejects_untrusted_targets_and_auth(serve, tmp_path):
    """普通配置不接受动态头或凭据，轮换签名/认证头或目的地址不能复用旧凭据。"""
    with _receiver(raw=True) as (url, first), _receiver(raw=True) as (other, second), serve() as client:
        _login(client, tmp_path)
        form = {'type': 'webhook', 'name': '构建', 'url': url, 'enabled': True, 'auth': 'header',
                'auth_header': 'X-Robot-Key', 'protocol': {'signature_header': 'X-Body-Digest'}}
        rejected = [
            {'url': url + '/{{ event.actor }}'},
            {'auth_header': '{{ event.actor }}'},
            {'protocol': {'signature_header': 'x-robot-key'}},
            {'protocol': {'headers': {'Host': 'elsewhere.invalid'}}},
            {'protocol': {'headers': {'X-Robot-Mode': '{{ data.mode }}'}}},
            {'protocol': {'headers': {'X-Api-Key': 'fake-secret'}}},
        ]
        for changes in rejected:
            reply = client.post(CHANNELS, json=form | {'token': 'fake-secret'} | changes)
            assert reply.status_code == 422 and 'fake-secret' not in reply.text
        created = client.post(CHANNELS, json=form | {'token': 'fake-secret', 'signing_secret': 'fake-signing'})
        channel_id = created.raise_for_status().json()['id']
        path = f'{CHANNELS}/{channel_id}'
        for changes in ({'url': other}, {'auth_header': 'X-Other-Key'},
                        {'protocol': {'signature_header': 'X-Other-Signature'}}):
            reply = client.put(path, json=form | changes)
            assert reply.status_code == 422 and 'fake-' not in reply.text
        assert not first and not second
        yaml_path = tmp_path / 'config/gateway.yaml'
        live = yaml.safe_load(yaml_path.read_text())
        live['channels'][0]['url'] = other
        yaml_path.write_text(yaml.safe_dump(live))
        assert client.get(CHANNELS).raise_for_status().json()[0]['url'] == url
        result = client.post(CHANNELS + '/test', json={'channel_id': channel_id}).raise_for_status()
        assert result.json()['status'] == 'success' and len(first) == 1 and not second


def test_retry_preserves_rendered_request(serve, tmp_path):
    """变更正文模板及同端点凭据后，重试仍发送原字节、原标识，使用新令牌。"""
    codes = iter((503, 202))
    with _receiver(lambda: next(codes), raw=True) as (url, requests), serve() as client:
        _login(client, tmp_path)
        client.put('/api/admin/retry-policy', json={'intervals_seconds': [2]}).raise_for_status()
        source = _source(client)
        form = {'type': 'webhook', 'name': '构建', 'url': url, 'enabled': True, 'auth': 'bearer',
                'protocol': {'body_format': 'text', 'body_template': '{{ repository }}: {{ message }}'}}
        channel = client.post(CHANNELS, json=form | {'token': 'sample-original'}).raise_for_status().json()['id']
        client.put(_RULE, json={'enabled': True, 'source_id': source, 'repository': 'lab/game', 'branch': 'main',
                                'channel_id': channel}).raise_for_status()
        trace = _push(client, source, payload=_MAIN).raise_for_status().json()['trace_id']
        _wait_task(client, trace, 'temporary')
        client.put(f'{CHANNELS}/{channel}', json=form | {
            'token': 'sample-replacement', 'protocol': {'body_format': 'form'},
        }).raise_for_status()
        done = _wait_task(client, trace, 'success')
        assert [attempt['http_status'] for attempt in done['attempts']] == [503, 202]
        timeline = client.get(f'/api/admin/events/{trace}/timeline').raise_for_status().json()
        # 协议快照只供发送；时间线仍呈现业务正文和每次尝试，而不返回请求体字节。
        [record] = timeline['deliveries']
        assert record['message'] == done['message'] and record['attempts'] == done['attempts']
        assert not {'body', 'body_format'}.intersection(done) and not {'body', 'body_format'}.intersection(record)
        first, second = requests
        assert first[3] == second[3] == f"lab/game: {done['message']}".encode()
        assert first[2]['Content-Type'] == second[2]['Content-Type'] == 'text/plain; charset=utf-8'
        assert first[2]['X-Delivery-ID'] == second[2]['X-Delivery-ID'] == done['delivery_id']
        assert [request[2]['Authorization'] for request in requests] == [
            'Bearer sample-original', 'Bearer sample-replacement']
