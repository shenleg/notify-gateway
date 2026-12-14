"""由 offline.sh 在无网络的应用容器中从回环 HTTP 入口验收导入和重建。"""

import hmac
import json
import re
import sys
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
    resources = re.findall(r'(?:src|href)="([^"]+)"', response.read().decode())
assert any(path.endswith('.js') for path in resources)
assert any(path.endswith('.css') for path in resources)
for path in resources:
    assert path.startswith('/assets/')
    with browser.open(origin + path, timeout=5) as response:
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
    assert not catalog['adapters']
else:
    assert not catalog['errors'] and catalog['adapters'][0]['id'] == 'build'
    installing = sys.argv[1] == 'installed'
    key = 'fictional-offline-test'
    if installing:
        source = call(sources, {'type': 'build', 'name': '离线构建', 'settings': {'site': 'qa', 'signing': key}})
        assert not source['enabled']
        call(sources + '/' + source['id'], {'enabled': True}, 'PATCH')
    [source] = call(sources)
    assert source['enabled'] and source['settings'] == {'site': 'qa'}
    body = Path('/adapters/sources/build/sample.json').read_bytes()
    signature = hmac.digest(key.encode(), body, 'sha256').hex()
    hook = Request(origin + '/hooks/' + source['id'], body, {'X-Build-Signature': signature})
    with browser.open(hook, timeout=5) as response:
        assert response.status == 202
        receipt = json.load(response)
    assert receipt['duplicate'] is not installing
    [event] = call('/api/admin/events')
    assert event['trace_id'] == receipt['trace_id'] and event['data']['build']['owner'] == 'bob'
    print(sys.argv[1], event['type'], event['trace_id'], 'duplicate:', receipt['duplicate'])
