"""由 offline.sh 在无网络的应用容器中从回环 HTTP 入口验收导入和重建。"""

import base64
import hmac
import json
import re
import sys
import time
from socket import socket
from http.cookiejar import CookieJar
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, Request, build_opener

browser = build_opener(HTTPCookieProcessor(CookieJar()))
origin = 'http://127.0.0.1:8080'


def call(path, body=None, method=None):
    """用会话请求站内 path，按 method 发送可选 JSON；返回 JSON，非成功响应透传。"""
    data = json.dumps(body).encode() if body else None
    request = Request(origin + path, data, {'Content-Type': 'application/json'}, method=method)
    with browser.open(request, timeout=5) as response:
        return json.load(response)


first = sys.argv[1] == 'first'
with browser.open(origin, timeout=5) as response:
    html = response.read().decode()
# 初始化和登录前也要提供标签页图标，并且离线镜像必须能以图片类型加载它。
favicon = re.search(r'<link\b[^>]*\brel="icon"[^>]*\bhref="([^"]+)"', html)
assert favicon, '首页未声明 favicon'
resources = re.findall(r'(?:src|href)="([^"]+)"', html)
assert any(path.endswith('.js') for path in resources)
assert any(path.endswith('.css') for path in resources)
for path in resources:
    assert path.startswith('/assets/')
    with browser.open(origin + path, timeout=5) as response:
        if path == favicon[1]:
            assert response.headers.get_content_type() == 'image/svg+xml'
        assert response.read()

account = {'username': 'sample', 'password': 'Fictitious-Password-123'}
assert call('/api/session') == {'initialized': not first, 'username': None}
if first:
    token = Path('/runtime/credentials/bootstrap').read_text().strip()
    call('/api/setup', {**account, 'token': token})
else:
    try:
        call('/api/setup', {**account, 'token': 'dummy'})
    except HTTPError as error:
        assert error.code == 409
    else:
        raise AssertionError('重建不应重新开放初始化')
call('/api/login', account)
settings = {'gateway_name': '示例隔离网关'}
if first:
    call('/api/admin/settings', settings, 'PUT')
assert call('/api/admin/settings') == settings
assert sum(e['action'] == 'setup' and e['success'] for e in call('/api/admin/audit')) == 1

# 镜像导入后才放置外置代码；同一个镜像要能完成发现、首次接收和重启去重。
sources = '/api/admin/sources'
catalog = call(sources + '/adapters')
if first:
    assert [adapter['id'] for adapter in catalog['adapters']] == ['jenkins-notification']
    assert not catalog['errors'] and call(sources) == []
else:
    assert [adapter['id'] for adapter in catalog['adapters']] == ['jenkins-notification', 'build']
    assert set(catalog['errors']) == {'jenkins-conflict'}
    assert '内置' in catalog['errors']['jenkins-conflict']
    installing = sys.argv[1] == 'installed'
    key = 'fictional-offline-test'
    if installing:
        source = call(sources, {'type': 'build', 'name': '离线构建', 'settings': {'site': 'qa', 'signing': key}})
        assert not source['enabled']
        call(sources + '/' + source['id'], {'enabled': True}, 'PATCH')
        jenkins = call(sources, {'type': 'jenkins-notification', 'name': '离线 Jenkins',
                                 'settings': {'username': 'fixture-user',
                                              'password': 'fictional-offline-password'}})
        assert not jenkins['enabled'] and 'password' not in str(jenkins)
        call(sources + '/' + jenkins['id'], {'enabled': True}, 'PATCH')
    all_sources = call(sources)
    source = next(item for item in all_sources if item['type'] == 'build')
    jenkins = next(item for item in all_sources if item['type'] == 'jenkins-notification')
    assert source['enabled'] and source['settings'] == {'site': 'qa'}
    assert jenkins['enabled'] and jenkins['settings'] == {'username': 'fixture-user'}
    assert 'fictional-offline-password' not in str(all_sources)
    body = Path('/adapters/sources/build/sample.json').read_bytes()
    signature = hmac.digest(key.encode(), body, 'sha256').hex()
    hook = Request(origin + '/hooks/' + source['id'], body, {'X-Build-Signature': signature})
    with browser.open(hook, timeout=5) as response:
        assert response.status == 202
        receipt = json.load(response)
    assert receipt['duplicate'] is not installing
    [event] = [item for item in call('/api/admin/events') if item['source_id'] == source['id']]
    assert event['trace_id'] == receipt['trace_id'] and event['data']['build']['owner'] == 'bob'
    jenkins_body = json.dumps({
        'job': {'name': 'offline-job', 'display_name': '离线作业', 'url': 'job/offline-job/',
                'build': {'number': 1, 'phase': 'COMPLETED', 'status': 'SUCCESS',
                          'timestamp': 1730000000123, 'url': 'job/offline-job/1/',
                          'full_url': 'https://ci.example.test/job/offline-job/1/'}},
    }, ensure_ascii=False).encode()
    authorization = 'Basic ' + base64.b64encode(b'fixture-user:fictional-offline-password').decode()
    jenkins_hook = Request(origin + '/hooks/' + jenkins['id'], jenkins_body, {
        'Content-Type': 'application/json;charset=UTF-8', 'Authorization': authorization})
    with browser.open(jenkins_hook, timeout=5) as response:
        assert response.status == 202
        jenkins_receipt = json.load(response)
    assert jenkins_receipt['duplicate'] is not installing
    jenkins_event = next(item for item in call('/api/admin/events')
                         if item['trace_id'] == jenkins_receipt['trace_id'])
    assert jenkins_event['type'] == 'jenkins.build.completed' and jenkins_event['actor'] is None
    print(sys.argv[1], event['type'], receipt['trace_id'], jenkins_event['type'],
          jenkins_receipt['trace_id'], 'duplicate:', receipt['duplicate'], jenkins_receipt['duplicate'])

assert call('/health/live') == {'alive': True}
assert call('/health/ready') == {'ready': True, 'config': 'ok', 'storage': 'ok', 'processor': 'ok'}
if sys.argv[1] == 'recreate':
    baseline = call('/api/admin/overview')['events']
    with socket() as endpoint:
        endpoint.bind(('127.0.0.1', 0))  # 保留不监听的本地端口，令出站连接确定失败。
        url = f'http://127.0.0.1:{endpoint.getsockname()[1]}/receive'
        channel = call('/api/admin/channels', {'type': 'webhook', 'name': '断网样例', 'url': url,
                                              'enabled': True, 'auth': 'none'})
        secret = 'fictional-container-source'
        source = call(sources, {'type': 'gitea', 'name': '容器验收', 'secret': secret})
        call(sources + '/' + source['id'], {'enabled': True}, 'PATCH')
        call('/api/admin/rules', [{'id': 'container-push', 'enabled': True, 'source_id': source['id'],
                                  'event_type': 'gitea.push', 'channel_ids': [channel['id']], 'conditions': [
                                      {'field': 'repository', 'op': 'eq', 'value': 'lab/game'},
                                      {'field': 'branch', 'op': 'eq', 'value': 'main'},
                                  ]}], 'PUT')
        for count, revision in enumerate(('b', 'c'), start=1):
            payload = json.dumps({'repository': {'id': 71, 'full_name': 'lab/game'},
                                  'ref': 'refs/heads/main', 'before': 'a' * 40, 'after': revision * 40,
                                  'sender': {'login': 'alice'}}).encode()
            signature = hmac.digest(secret.encode(), payload, 'sha256').hex()
            push = Request(origin + '/hooks/' + source['id'], payload, {'X-Gitea-Event-Type': 'push',
                           'X-Gitea-Event': 'push', 'Content-Type': 'application/json', 'X-Gitea-Signature': signature})
            with browser.open(push, timeout=5) as response:
                assert response.status == 202
            deadline = time.monotonic() + 5  # 等待正式尝试落盘，避免把待发误判为渠道异常。
            while time.monotonic() < deadline:
                summary = call('/api/admin/overview')
                if summary['events'] == baseline + count and summary['channels'][0]['status'] == 'error':
                    break
                time.sleep(0.05)
            else:
                raise AssertionError('未观察到正式投递异常')
            assert call('/health/ready')['ready']
        print('断网渠道显示异常；网关保持就绪且继续接收事件')
