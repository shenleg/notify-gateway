"""由 offline.sh 在无网络的应用容器中从回环 HTTP 入口验收导入和重建。"""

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
