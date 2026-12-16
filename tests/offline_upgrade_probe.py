"""在无网络容器内用管理 API、回环接收端与实际挂载验证跨版本升级。"""

import hmac
import json
import re
import sys
import time
from http.cookiejar import CookieJar
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener

import yaml

_ORIGIN = 'http://127.0.0.1:8080'
_TARGET = 'http://127.0.0.1:18081/receive'
_ADMIN = '/api/admin'
_CONTROL = _ADMIN + '/notification-controls'
_CONFIG = _ADMIN + '/config'
_ACCOUNT = {'username': 'upgrade-test', 'password': 'Fictitious-Upgrade-Only!'}
_KEY = 'synthetic-upgrade-source-secret'
_TOKEN = 'synthetic-upgrade-channel-token'
_SCOPE = {'scope': 'global', 'key': ''}
_HOME = Path('/runtime')
_FIXTURE = _HOME / 'upgrade-fixture'
_BROWSER = build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()))


def _fetch(path, body=None, *, method=None, headers=None, status=200):
    """向回环网关请求 path，返回原始响应；意外状态或连接失败直接报错。"""
    assert path.startswith('/') and not path.startswith('//'), path
    data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
    request = Request(_ORIGIN + path, data, {'Content-Type': 'application/json', **(headers or {})}, method=method)
    with _BROWSER.open(request, timeout=5) as response:
        assert response.status == status, (path, response.status)
        return response.read()


def _call(path, body=None, **options):
    """解析 path 的 JSON 响应；请求选项传给 _fetch，HTTP 或解析异常透传。"""
    return json.loads(_fetch(path, body, **options))


def _assets_and_ready():
    """校验新版就绪接口与本地打包资源；不满足离线启动条件时抛错。"""
    assert _call('/health/live')['alive'] is True
    assert _call('/health/ready')['ready'] is True
    resources = re.findall(r'(?:src|href)="([^"]+)"', _fetch('/').decode())
    assert any(path.endswith('.js') for path in resources)
    assert any(path.endswith('.css') for path in resources)
    for path in resources:
        assert path.startswith('/assets/') and _fetch(path), path


def _login(first):
    """first 时完成一次性初始化，否则用原账号登录；无返回值，HTTP 或断言异常透传。"""
    assert _call('/api/session') == {'initialized': not first, 'username': None}
    if first:
        token = (_HOME / 'credentials/bootstrap').read_text().strip()
        _call('/api/setup', _ACCOUNT | {'token': token}, status=201)
    assert _call('/api/login', _ACCOUNT) == {'username': _ACCOUNT['username']}
    assert sum(row['action'] == 'setup' and row['success'] for row in _call(_ADMIN + '/audit')) == 1


def _config():
    """核对有效 YAML、表单和历史不泄露凭据，并返回可跨版本比较的配置快照；失败抛错。"""
    current = _call(_CONFIG)
    assert current['error'] is None
    disk = (_HOME / 'config/gateway.yaml').read_text()
    assert disk == current['yaml'] == _fetch(_CONFIG + '/export').decode()
    assert _call(_ADMIN + '/settings')['gateway_name'] == yaml.safe_load(disk)['gateway_name']
    versions = [_call(f'{_CONFIG}/versions/{entry["version"]}') for entry in _call(_CONFIG + '/versions')]
    for secret in (_KEY, _TOKEN, _ACCOUNT['password']):
        assert secret not in disk + json.dumps(versions) + json.dumps(_call(_ADMIN + '/audit'))
    return {'current': current, 'versions': versions}


def _emit(source, suffix, message):
    """向 source 上报带独立提交 suffix 和正文的合成推送，返回追踪 ID；失败抛错。"""
    payload = {'repository': {'id': 71, 'full_name': 'lab/upgrade', 'default_branch': 'main'},
               'ref': 'refs/heads/main', 'before': 'a' * 40, 'after': suffix * 40,
               'sender': {'login': 'fixture'}, 'pusher': {'login': 'fixture'},
               'head_commit': {'timestamp': '2026-12-10T12:00:00+08:00', 'message': message}}
    signature = hmac.digest(_KEY.encode(), json.dumps(payload, ensure_ascii=False).encode(), 'sha256').hex()
    receipt = _call('/hooks/' + source, payload, status=202, headers={
        'X-Gitea-Event': 'push', 'X-Gitea-Event-Type': 'push', 'X-Gitea-Signature': signature})
    assert not receipt['duplicate']
    return receipt['trace_id']


def _task(trace, status):
    """等待 trace 的唯一正式任务达到 status，返回任务；重复任务、HTTP 或等待失败抛错。"""
    deadline = time.monotonic() + 8  # 只为异步结算和实际回环投递留出窗口。
    while time.monotonic() < deadline:
        tasks = _call(f'{_ADMIN}/deliveries?trace_id={trace}')
        if tasks:
            [task] = tasks
            if task['status'] == status:
                return task
        time.sleep(0.05)
    raise AssertionError((trace, status, tasks))


def _event(trace):
    """从事件后台列表读取跨版稳定的历史字段；记录缺失或请求失败抛错。"""
    [row] = [event for event in _call(_ADMIN + '/events') if event['trace_id'] == trace]
    return {key: row[key] for key in ('trace_id', 'event_id', 'source_id', 'received_at', 'repository',
                                      'data', 'status', 'rule_results')}


def _snapshot(task):
    """提取 task 的固定投递属性供跨版本比对；字段缺失抛错。"""
    return {key: task[key] for key in ('delivery_id', 'notification_id', 'channel_id', 'address', 'message', 'created_at')}


def _expected_request(task):
    """按公开 Webhook 契约由 task 给出预期接收内容；字段缺失抛错。"""
    return {'path': '/receive', 'auth': True,
            'body': {key: task[key] for key in ('delivery_id', 'notification_id', 'message')}}


def _received():
    """读取跨容器重建保留的接收端流水，返回实收请求；解析或文件错误透传。"""
    return [json.loads(line) for line in (_FIXTURE / 'received.jsonl').read_text().splitlines()]


def _audit(action):
    """确认全局暂停或恢复 action 有一次成功的操作记录；请求或断言失败抛错。"""
    [entry] = [row for row in _call(_ADMIN + '/audit') if row['action'] == 'notification_control.' + action]
    assert entry['success'] and entry['details'] == _SCOPE | {'cancelled': 0}


class _Receiver(BaseHTTPRequestHandler):
    """用容器回环接收正式通知；只落盘合成报文与认证是否匹配，不保存认证头。"""

    def do_POST(self):
        """追加一条实收事实并回复 202；报文或文件错误直接失败。"""
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        auth = self.headers.get('Authorization') == f'Bearer {_TOKEN}'
        with (_FIXTURE / 'received.jsonl').open('a') as ledger:
            ledger.write(json.dumps({'path': self.path, 'auth': auth, 'body': body}) + '\n')
        self.send_response(202)
        self.end_headers()


def _seed():
    """用旧版真实管理路径建立成功历史和暂停积压；无返回值，任何核对失败抛错。"""
    _login(first=True)
    source = _call(_ADMIN + '/sources', {'type': 'gitea', 'name': '合成来源', 'secret': _KEY}, status=201)['id']
    channel = _call(_ADMIN + '/channels', {'type': 'webhook', 'name': '回环接收端', 'url': _TARGET,
                                         'enabled': True, 'auth': 'bearer', 'token': _TOKEN}, status=201)['id']
    rule = {'enabled': True, 'source_id': source, 'repository': 'lab/upgrade', 'branch': 'main', 'channel_id': channel}
    assert _call(_ADMIN + '/rules/push', rule, method='PUT') == rule
    assert yaml.safe_load(_call(_CONFIG)['yaml'])['push_rule'] == rule
    for name in ('离线升级历史名称', '离线升级当前名称'):
        _call(_ADMIN + '/settings', {'gateway_name': name}, method='PUT')
    config = _config()
    assert yaml.safe_load(config['versions'][1]['yaml'])['gateway_name'] == '离线升级历史名称'

    sent_trace = _emit(source, 'b', '升级前已经送达')
    sent = _task(sent_trace, 'success')
    [attempt] = sent['attempts']
    assert attempt['status'] == 'success' and attempt['http_status'] == 202
    assert '升级前已经送达' in sent['message'] and _received() == [_expected_request(sent)]
    _call(_CONTROL, _SCOPE | {'mode': 'paused'}, method='PUT')
    _audit('pause')
    pending_trace = _emit(source, 'c', '暂停时保留的原正文')
    pending = _task(pending_trace, 'pending')
    assert pending['control_mode'] == 'paused' and pending['attempts'] == []
    assert '暂停时保留的原正文' in pending['message'] and _received() == [_expected_request(sent)]
    state = {'config': config, 'sent': sent, 'pending': pending,
             'events': [_event(sent_trace), _event(pending_trace)]}
    (_FIXTURE / 'before.json').write_text(json.dumps(state, ensure_ascii=False))
    print(f'旧版：配置版本 {config["current"]["version"]}；实收 1；已成功 {sent["delivery_id"]}；暂停 {pending["delivery_id"]}')


def _verify_upgrade():
    """核对跨版配置、任务和实收，再经管理恢复原积压；无返回值，失败抛错。"""
    _assets_and_ready()
    _login(first=False)
    state = json.loads((_FIXTURE / 'before.json').read_text())
    upgraded = _config()
    previous = state['config']
    if upgraded != previous:
        # 新版把旧首登推送转入规则列表；原快照须完整保留，只追加新版配置。
        old = yaml.safe_load(previous['current']['yaml'])
        push = old.pop('push_rule')
        route = {'id': 'push_rule', 'enabled': True, 'source_id': push['source_id'], 'event_type': 'gitea.push',
                 'conditions': {'all': [{'field': field, 'op': 'eq', 'value': push[field]}
                                        for field in ('repository', 'branch')]},
                 'channel_ids': [push['channel_id']], 'template_id': '', 'stop': False}
        old['rules'] = [route, *old.get('rules', [])]
        assert yaml.safe_load(upgraded['current']['yaml']) == old
        assert upgraded['versions'][1:] == previous['versions']
        assert _call(_ADMIN + '/rules') == old['rules']
    assert _call(_CONTROL) == [_SCOPE | {'mode': 'paused'}]
    _audit('pause')
    sent, pending = state['sent'], state['pending']
    for event in state['events']:
        assert _event(event['trace_id']) == event
    upgraded_sent = _task(sent['trace_id'], 'success')
    upgraded_pending = _task(pending['trace_id'], 'pending')
    assert _snapshot(upgraded_sent) == _snapshot(sent) and upgraded_sent['attempts'] == sent['attempts']
    assert _snapshot(upgraded_pending) == _snapshot(pending) and upgraded_pending['attempts'] == []
    assert upgraded_pending['control_mode'] == 'paused' and _received() == [_expected_request(sent)]
    print(f'升级后、恢复前：历史版本 {len(state["config"]["versions"])}；事件 2；实收仍为 1；暂停仍存在')
    _call(_CONTROL, _SCOPE | {'mode': 'open'}, method='PUT')
    _audit('open')
    resumed = _task(pending['trace_id'], 'success')
    assert _snapshot(resumed) == _snapshot(pending)
    [attempt] = resumed['attempts']
    assert attempt['status'] == 'success' and attempt['http_status'] == 202
    assert _task(sent['trace_id'], 'success')['attempts'] == sent['attempts']
    assert _call(_CONTROL) == []
    assert len(_call(_ADMIN + '/deliveries')) == 2
    assert _received() == [_expected_request(sent), _expected_request(pending)]
    print(f'恢复后：原任务 {resumed["delivery_id"]} 首次发送并成功；成功任务未重发；实收 2')


def _main(stage):
    """按 stage 执行空白启动、旧版造数或新版复验；阶段错误和行为断言异常透传。"""
    if stage == 'blank':
        _assets_and_ready()
        _login(first=True)
        assert _call(_CONTROL) == [] and _call(_ADMIN + '/deliveries') == []
        assert _call(_ADMIN + '/events') == []
        print('空白新版：离线就绪，JS/CSS 可读，首次初始化和登录成功，无事件和任务')
        return
    assert stage in ('seed', 'upgrade'), stage
    _FIXTURE.mkdir(exist_ok=True)
    with HTTPServer(('127.0.0.1', 18081), _Receiver) as receiver:
        thread = Thread(target=receiver.serve_forever)
        thread.start()
        try:
            (_seed if stage == 'seed' else _verify_upgrade)()
        finally:
            receiver.shutdown()
            thread.join()


if __name__ == '__main__':
    _main(sys.argv[1])
