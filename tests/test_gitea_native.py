"""使用官方 Gitea 28.1.0，验证原生订阅、网关和受控接收端。

将官方 linux-amd64.xz 与同目录发布的 .sha256 核对后，解压到独立目录，
赋予二进制执行权限。在仓库根目录、已安装开发依赖的环境下运行：

    export GITEA_BIN=/绝对路径/gitea
    export GITEA_NATIVE_EVIDENCE=/绝对路径/脱敏样本.json  # 可选
    unshare -Urn sh -c 'ip link set lo up && exec unshare --map-user=1000 --map-group=1000 \
        python -m pytest -q tests/test_gitea_native.py'

第二层用户命名空间避免 Gitea 以 UID 0 启动；需要非特权 user namespace。
SQLite、虚构仓库和账号由测试新建，只有回环地址，未启用内网通。样本是字段投影，
签名、原始投递 UUID 和连接地址不导出；摘要来自原始字节。原生历史重投使用
Gitea 设置页；只有「同一传输重复」场景将实际签名报文原样向另一事件源上报两次。
"""

import hashlib
import hmac
import json
import os
import re
import secrets
import socket
import subprocess
import time
from contextlib import contextmanager
from html import unescape
from pathlib import Path

import httpx
import pytest
import yaml

from test_channels import _create as _webhook_channel, _receiver
from test_smtp import _form, _mailbox
from test_sources import _create, _login, _records


@contextmanager
def _gitea(home):
    """启动 GITEA_BIN 指定的本地版本，提供工作目录隔离的 HTTP 客户端；启动失败显示实例日志。"""
    if not (binary := os.environ.get('GITEA_BIN')):
        pytest.skip('设置 GITEA_BIN 以运行官方 Gitea 原生验收')
    assert 'gitea version 28.1.0 ' in subprocess.check_output([binary, '--version'], text=True)
    home.mkdir(mode=0o700)
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    url = f'http://127.0.0.1:{port}'
    ini = home / 'app.ini'
    ini.write_text(f'''RUN_MODE = prod
[server]
HTTP_ADDR = 127.0.0.1
HTTP_PORT = {port}
ROOT_URL = {url}/
OFFLINE_MODE = true
DISABLE_SSH = true
APP_DATA_PATH = {home}/data
[database]
DB_TYPE = sqlite3
PATH = {home}/data/gitea.db
[repository]
ROOT = {home}/repositories
DEFAULT_BRANCH = main
[security]
INSTALL_LOCK = true
[webhook]
ALLOWED_HOST_LIST = 127.0.0.1
[log]
LEVEL = Warn
''')
    argv = [binary, '--work-path', str(home), '--config', str(ini)]
    env = {**os.environ, 'HOME': str(home), 'GIT_CONFIG_NOSYSTEM': '1'}
    with (home / 'server.log').open('w') as log, httpx.Client(base_url=url, trust_env=False) as api:
        proc = subprocess.Popen([*argv, 'web'], env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            for _ in range(200):  # SQLite 首次启动需要迁移表结构。
                try:
                    if api.get('/api/v1/version').is_success:
                        break
                except httpx.ConnectError:
                    pass
                if proc.poll() is not None:
                    break
                time.sleep(0.05)
            else:
                pytest.fail(f'Gitea 启动超时：{log.name}')
            assert proc.poll() is None, Path(log.name).read_text()
            yield api, argv, env
        finally:
            proc.terminate()
            proc.wait(timeout=10)


def _user(argv, env, name, *, admin=False):
    """在隔离实例初始化账号并返回本轮临时密码；CLI 出错时抛出。"""
    password = secrets.token_urlsafe(24)
    subprocess.run([*argv, 'admin', 'user', 'create', '--username', name, '--password', password,
                    '--email', f'{name}@example.test', '--must-change-password=false',
                    *(['--admin'] if admin else [])], env=env, check=True, stdout=subprocess.DEVNULL)
    return name, password


def _call(api, user, method, path, data=None):
    """用指定用户执行本地 Gitea API 操作，返回响应 JSON（如有）；HTTP 失败直接抛出。"""
    response = api.request(method, '/api/v1' + path, auth=user, json=data)
    assert response.is_success, (method, path, response.status_code, response.text)
    return response.json() if response.content else None


def _wait(predicate):
    """等待原生队列或网关异步结果，返回首个真值，超时抛出断言异常。"""
    until = time.monotonic() + 12
    while time.monotonic() < until:
        if result := predicate():
            return result
        time.sleep(0.05)
    raise AssertionError('未观察到预期的异步结果')


def test_native_gitea(serve, tmp_path):
    """原生事件经签名入口和示例策略发送给正确的受控接收端，或留下不通知的证据。"""
    with _gitea(tmp_path / 'gitea') as (api, argv, env):
        alice = _user(argv, env, 'alice', admin=True)
        bob = _user(argv, env, 'bob')
        carol = _user(argv, env, 'carol')
        _call(api, alice, 'POST', '/user/repos', {'name': 'probe', 'auto_init': True, 'default_branch': 'main'})
        repo = '/repos/alice/probe'
        for user in (bob, carol):
            _call(api, alice, 'PUT', f'{repo}/collaborators/{user[0]}', {'permission': 'write'})
        secret = secrets.token_urlsafe(32)
        with _receiver(raw=True) as (capture_url, captured), _receiver() as (out_url, out), \
                _mailbox() as (smtp_port, mail), serve() as gateway:
            _login(gateway, tmp_path)
            source = _create(gateway, secret=secret)
            ingress = str(gateway.base_url).rstrip('/') + f'/hooks/{source}'
            events = ['push', 'pull_request', 'pull_request_review_request', 'pull_request_review',
                      'issues', 'issue_assign', 'issue_comment', 'pull_request_comment']
            hooks = {}
            for endpoint in (capture_url, ingress):
                hook = _call(api, alice, 'POST', f'{repo}/hooks', {'type': 'gitea', 'active': True,
                    'events': events, 'config': {'url': endpoint, 'content_type': 'json', 'secret': secret}})
                assert set(events) <= set(hook['events'])
                hooks[endpoint] = hook['id']
            _run_cases(api, alice, bob, carol, repo, env, tmp_path, gateway, source,
                       out_url, out, smtp_port, mail, captured, secret, hooks[capture_url], hooks[ingress])


def _run_cases(api, alice, bob, carol, repo, env, home, gateway, source,
               out_url, out, smtp_port, mail, captured, secret, capture_hook, ingress_hook):
    """执行并断言一个仓库的原生订阅场景；保留选择性脱敏证据，失败透传。"""

    api.get('/user/login').raise_for_status()
    logged_in = api.post('/user/login', data={'user_name': alice[0], 'password': alice[1]},
                         headers={'Origin': str(api.base_url)})
    assert logged_in.is_redirect, logged_in.status_code

    def replay(hook, uuid=None):
        """从 Web 管理页重投指定或最近的历史任务；登录、查找或请求失败时抛出。"""
        path = f'/alice/probe/settings/hooks/{hook}'
        page = api.get(path).raise_for_status().text
        urls = re.findall(r'action="([^\"]+/replay/[^\"]+)"', page)
        target = next(url for url in urls if uuid is None or url.endswith('/' + uuid))
        response = api.post(unescape(target), headers={'Origin': str(api.base_url)})
        assert response.is_redirect, response.status_code

    rules_path = '/api/admin/rules'
    push_path = rules_path + '/push'
    web = _webhook_channel(gateway, out_url)
    smtp = gateway.post('/api/admin/channels', json=_form(smtp_port)).raise_for_status().json()['id']
    for name, _ in (alice, bob, carol):
        gateway.post('/api/admin/people', json={'name': name, 'email': f'{name}@example.test',
            'accounts': [{'source_id': source, 'account': name}]}).raise_for_status()
    kinds = {'pull_request.opened', 'pull_request.closed', 'pull_request.reopened', 'pull_request.merged',
             'issue.opened', 'issue.closed', 'pull_request.review_requested',
             'pull_request.review_approved', 'pull_request.review_rejected', 'pull_request.review_comment',
             'issue.assigned', 'issue.comment', 'pull_request.comment'}
    templates = gateway.get('/api/admin/templates').raise_for_status().json()
    rules = []
    for template in templates:
        event_type = template.get('event_type', '')
        if event_type.removeprefix('gitea.') not in kinds or template['name'] in ('Issue 指派', 'Issue 关闭'):
            continue
        target = {'请求评审': 'data.reviewer', 'Issue 指派个人提醒': 'data.assignees',
                  'Issue 评论提及': 'data.mentions', 'PR 评论提及': 'data.mentions'}.get(template['name'])
        if template['name'].startswith('评审') or template['name'] == 'Issue 关闭个人提醒':
            target = 'data.author'
        rule = dict(id=template['id'], enabled=False, source_id=source, event_type=event_type,
                    conditions={'field': 'repository', 'op': 'eq', 'value': 'alice/probe'},
                    channel_ids=[smtp if target else web], template_id=template['id'], stop=False)
        if target:
            rule['targets'] = [{'kind': 'dynamic_person', 'field': target}]
        rules.append(rule)
    assert len(rules) == len(kinds)
    assert gateway.get(rules_path).raise_for_status().json() == []
    assert not gateway.get(push_path).raise_for_status().json()['enabled']
    gateway.put(rules_path, json=rules).raise_for_status()
    push = dict(enabled=False, source_id=source, channel_id=web, repository='alice/probe', branch='main')
    gateway.put(push_path, json=push).raise_for_status()

    seen = set()
    samples = []

    def save_evidence():
        """写入可选的脱敏采样文件；未配置路径时不落盘，写入失败透传。"""
        if path := os.getenv('GITEA_NATIVE_EVIDENCE'):
            Path(path).write_text(json.dumps(samples, indent=2, ensure_ascii=False) + '\n')

    def take(label, exact, action=None):
        """从独立订阅取一条未消费的原生报文，验签并记录允许公开的字段；未收到时失败。"""
        def find():
            """返回指定精确类型和动作的下一条原生投递，否则返回空；解码失败透传。"""
            for _, _, headers, raw in captured:
                key = headers['X-Gitea-Delivery']
                if key in seen or headers['X-Gitea-Event-Type'] != exact:
                    continue
                payload = json.loads(raw)
                if payload.get('action') == action:
                    assert hmac.digest(secret.encode(), raw, 'sha256').hex() == headers['X-Gitea-Signature']
                    return key, headers, payload, raw
        key, headers, payload, raw = _wait(find)
        seen.add(key)
        assert headers['Content-Type'] == 'application/json'
        sample = dict(step=label, event=headers['X-Gitea-Event'], exact=exact,
                      delivery=f'delivery-{len(samples) + 1}',
                      body_sha256=hashlib.sha256(raw).hexdigest(),
                      action=action, sender=payload['sender']['login'])
        for name, fields in {'repository': ('full_name', 'default_branch'),
                'pull_request': ('id', 'number', 'merged', 'requested_reviewers'),
                'issue': ('id', 'number', 'assignee', 'assignees'), 'requested_reviewer': ('id', 'login'),
                'review': ('type', 'content'), 'comment': ('id', 'body')}.items():
            if value := payload.get(name):
                sample[name] = {field: ([entry['login'] for entry in value[field]] if isinstance(value[field], list)
                                        else value[field].get('login') if isinstance(value[field], dict)
                                        else value[field]) for field in fields if field in value}
        for name in ('ref', 'before', 'after', 'is_pull'):
            if name in payload:
                sample[name] = payload[name]
        samples.append(sample)
        save_evidence()
        return payload

    def records(kind, count):
        """等待网关保存指定类型的足量记录，返回匹配项；HTTP 或超时错误透传。"""
        return _wait(lambda: rows if len(rows := [r for r in _records(gateway)
            if r['type'] == 'gitea.' + kind]) >= count else None)

    local = home / 'checkout'
    remote = f'http://{alice[0]}:{alice[1]}@127.0.0.1:{api.base_url.port}/alice/probe.git'
    subprocess.run(['git', 'clone', '-q', remote, str(local)], env=env, check=True)
    for key, value in (('user.name', 'Fixture Alice'), ('user.email', 'alice@example.test')):
        subprocess.run(['git', '-C', str(local), 'config', key, value], env=env, check=True)

    def git(*args):
        """在虚构仓库中执行普通 Git 操作，失败透传，不返回内容。"""
        subprocess.run(['git', '-C', str(local), *args], env=env, check=True)

    def commit(line):
        """以指定内容覆盖虚构文件并生成提交，Git 或文件系统失败透传。"""
        (local / 'probe.txt').write_text(line + '\n')
        git('add', 'probe.txt')
        git('commit', '-qm', line)

    commit('通知关闭')
    git('push', '-q', 'origin', 'main')
    take('disabled-main', 'push')
    assert records('push', 1)[0]['status'] == 'unmatched' and not out and not mail
    gateway.put(push_path, json=push | {'enabled': True}).raise_for_status()
    enabled = [rule | {'enabled': True} for rule in rules]
    gateway.put(rules_path, json=enabled).raise_for_status()
    config = (home / 'config/gateway.yaml').read_text()
    assert yaml.safe_load(config)['rules'] == gateway.get(rules_path).raise_for_status().json()
    audit = gateway.get('/api/admin/audit').raise_for_status()
    assert [row['action'] for row in audit.json()[:2]] == ['rules.update', 'rule.enable']
    assert secret not in config + audit.text

    for n in (2, 3):
        commit(f'独立推送 {n}')
        git('push', '-q', 'origin', 'main')
        assert take(f'main-{n}', 'push')['ref'] == 'refs/heads/main'
        records('push', n)
        assert f'独立推送 {n}' in _wait(lambda: len(out) >= n - 1 and out[n - 2][2]['message'])
    original = next((headers['X-Gitea-Delivery'], raw) for _, _, headers, raw in captured
                    if json.loads(raw).get('head_commit', {}).get('message', '').strip() == '独立推送 3')
    replay(capture_hook, original[0])
    take('main-3-history-replay', 'push')
    replayed = next((headers['X-Gitea-Delivery'], raw) for _, _, headers, raw in reversed(captured)
                    if headers['X-Gitea-Event-Type'] == 'push')
    assert replayed[0] != original[0] and replayed[1] == original[1]
    replay(ingress_hook)
    _wait(lambda: any(row['duplicates'] == 1 for row in records('push', 3)))
    assert len(records('push', 3)) == 3 and len(out) == 2

    git('switch', '-qc', 'review')
    commit('评审用变更')
    git('push', '-q', 'origin', 'review')
    take('non-main', 'push')
    records('push', 4)
    assert len(out) == 2

    def repo_call(user, method, path, data=None):
        """在虚构仓库下调用 API，返回 Gitea 响应；失败透传。"""
        return _call(api, user, method, repo + path, data)

    pr = repo_call(alice, 'POST', '/pulls', dict(title='评审测试 PR', base='main', head='review',
                                          reviewers=['bob']))['number']
    pulls = f'/pulls/{pr}'
    take('preselected-bob', 'pull_request_review_request', 'review_requested')
    take('pr-open', 'pull_request', 'opened')
    records('pull_request.opened', 1)
    records('pull_request.review_requested', 1)
    repo_call(alice, 'POST', pulls + '/requested_reviewers', {'reviewers': ['carol']})
    first_request = take('request-carol', 'pull_request_review_request', 'review_requested')
    repo_call(alice, 'DELETE', pulls + '/requested_reviewers', {'reviewers': ['carol']})
    take('remove-carol', 'pull_request_review_request', 'review_request_removed')
    records('pull_request.review_request_removed', 1)
    repo_call(alice, 'POST', pulls + '/requested_reviewers', {'reviewers': ['carol']})
    second_request = take('request-carol-again', 'pull_request_review_request', 'review_requested')
    assert first_request['requested_reviewer'] == second_request['requested_reviewer']
    assert not {'review_id', 'request_id', 'requested_at'} & first_request.keys()
    records('pull_request.review_requested', 3)
    original_request_uuid = next(headers['X-Gitea-Delivery'] for _, _, headers, raw in reversed(captured)
        if json.loads(raw).get('action') == 'review_requested')
    replay(capture_hook, original_request_uuid)
    assert take('request-carol-history-replay', 'pull_request_review_request', 'review_requested') == second_request
    replay(ingress_hook)
    assert all(r['duplicates'] == 0 for r in records('pull_request.review_requested', 4))
    # 历史重投会改 UUID；另用独立实例将实收 HTTP 原样交给入口两次，区分同一投递的传输重复。
    transport_source = _create(gateway, '重复投递验证', secret=secret)
    _, _, native_headers, native_body = captured[-1]
    headers = {key: native_headers[key] for key in ('Content-Type', 'X-Gitea-Signature',
               'X-Gitea-Event-Type', 'X-Gitea-Event', 'X-Gitea-Delivery')}
    same_request = [gateway.post(f'/hooks/{transport_source}', headers=headers, content=native_body)
                    .raise_for_status().json() for _ in range(2)]
    assert same_request[0]['duplicate'] is False
    assert same_request[1] == same_request[0] | {'duplicate': True}
    for event, name, user in [('REQUEST_CHANGES', 'rejected', bob), ('COMMENT', 'comment', carol),
                              ('APPROVED', 'approved', bob)]:
        repo_call(user, 'POST', pulls + '/reviews', {'event': event, 'body': f'虚构评审 {name}'})
        take('review-' + name, 'pull_request_review_' + name, 'reviewed')
        records('pull_request.review_' + name, 1)

    issue = repo_call(alice, 'POST', '/issues', {'title': '通知测试 Issue'})['number']
    issues = f'/issues/{issue}'
    take('issue-open', 'issues', 'opened')
    records('issue.opened', 1)
    repo_call(bob, 'PATCH', issues, {'assignees': ['carol']})
    assert [u['login'] for u in take('issue-assign', 'issue_assign', 'assigned')['issue']['assignees']] == ['carol']
    records('issue.assigned', 1)
    repo_call(bob, 'PATCH', issues, {'assignees': ['carol', 'alice']})
    assignment = take('issue-add-alice', 'issue_assign', 'assigned')
    assert set(u['login'] for u in assignment['issue']['assignees']) == {'alice', 'carol'}
    assert 'assignee' not in assignment  # 顶层没有本次变动的人；只能通知快照中的当前名单。
    records('issue.assigned', 2)
    for index, name in ((issue, 'issue'), (pr, 'pull_request')):
        for body in ('没有点名', '请 @carol 核对'):
            repo_call(bob, 'POST', f'/issues/{index}/comments', {'body': body})
            take(f'{name}-{body}', name + '_comment', 'created')
        rows = records(name + '.comment', 2)
        [no_mention] = [r for r in rows if not r['data']['mentions']]
        timeline = gateway.get(f"/api/admin/events/{no_mention['trace_id']}/timeline").raise_for_status().json()
        assert timeline['deliveries'] == []
    repo_call(bob, 'PATCH', issues, {'state': 'closed'})
    take('issue-close', 'issues', 'closed')
    records('issue.closed', 1)
    # 重开是原生事件，但现有 Issue 路由契约不支持重开；不要把它当成关闭或创建。
    repo_call(bob, 'PATCH', issues, {'state': 'open'})
    take('issue-reopen', 'issues', 'reopened')
    assert len(records('issue.closed', 1)) == len(records('issue.opened', 1)) == 1
    repo_call(alice, 'PATCH', pulls, {'state': 'closed'})
    assert take('pr-close', 'pull_request', 'closed')['pull_request']['merged'] is False
    records('pull_request.closed', 1)
    repo_call(alice, 'PATCH', pulls, {'state': 'open'})
    take('pr-reopen', 'pull_request', 'reopened')
    records('pull_request.reopened', 1)
    repo_call(alice, 'POST', pulls + '/merge', {'do': 'merge'})
    assert take('pr-merge', 'pull_request', 'closed')['pull_request']['merged'] is True
    records('pull_request.merged', 1)
    want = [('bob', '请求评审'), ('carol', '请求评审'), ('carol', '请求评审'),
            ('carol', '请求评审'),  # 历史重投换 UUID，原生报文无法可靠辨别。
            ('alice', '评审要求修改'), ('alice', '评审仅评论'), ('alice', '评审批准'),
            ('carol', 'Issue 指派个人提醒'), ('carol', 'Issue 指派个人提醒'), ('alice', 'Issue 指派个人提醒'),
            ('carol', 'Issue 评论提及'), ('carol', 'PR 评论提及'),
            ('alice', 'Issue 关闭个人提醒')]
    _wait(lambda: len(mail) >= len(want))
    assert sorted((msg['To'], msg['Subject']) for _, _, msg in mail) == sorted(
        (f'{name}@example.test', subject) for name, subject in want)
    for _, envelope, msg in mail:
        assert [r.lower() for r in envelope] == [f'to:<{msg["To"]}>']
        assert '/alice/probe/' in msg.get_body(('plain',)).get_content()
    names = ['PR 创建', 'PR 关闭', 'PR 重新打开', 'PR 合并', 'Issue 创建']
    _wait(lambda: all(any(name in body['message'] for _, _, body in out) for name in names))
