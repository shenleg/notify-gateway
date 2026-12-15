"""用 Gitea 28.1.0 原生字段构造虚构样例，核对生命周期事件、规则和实际通知。"""

import os

import yaml
from playwright.sync_api import expect, sync_playwright

from test_channels import _create as _channel, _receiver
from test_delivery import _wait_task
from test_sources import _ACCOUNT, _SECRET, _create, _login, _push, _records


_REPO = {'id': 7, 'full_name': 'lab/game'}
_PR = {'id': 31, 'number': 9, 'title': '修复存档', 'user': {'login': 'alice'},
       'html_url': 'https://git.example/lab/game/pulls/9', 'merged': False,
       'created_at': '2026-12-10T10:00:00Z', 'updated_at': '2026-12-10T11:00:00Z'}


def _send(client, source, kind, action, item):
    """经 client 向 source 上报 kind、action 和对象快照 item，返回签名请求响应，网络错误透传。"""
    field = 'pull_request' if kind == 'pull_request' else 'issue'
    payload = {'repository': _REPO, 'sender': {'login': 'bob'}, 'action': action, field: item}
    headers = {'X-Gitea-Event-Type': kind, 'X-Gitea-Event': 'pull_request' if field == 'pull_request' else 'issues'}
    return _push(client, source, payload=payload, headers=headers)


def test_pull_request_transitions(serve, tmp_path):
    """同一 PR 的关闭、重新打开、再次关闭和合并独立；换投递 UUID 重投不重复。"""
    with serve() as client:
        _login(client, tmp_path)
        source = _create(client)
        closed = _PR | {'closed_at': '2026-12-10T10:30:00Z'}
        merged = _PR | {'merged': True, 'merged_at': '2026-12-10T12:00:00Z', 'merge_commit_sha': 'c' * 40}
        for action, item, expected, time_field in [
            ('opened', _PR, 'gitea.pull_request.opened', 'created_at'),
            ('closed', closed, 'gitea.pull_request.closed', 'closed_at'),
            ('reopened', _PR, 'gitea.pull_request.reopened', 'updated_at'),
            ('closed', _PR | {'closed_at': '2026-12-10T11:10:00Z'}, 'gitea.pull_request.closed', 'closed_at'),
            ('closed', merged, 'gitea.pull_request.merged', 'merged_at'),
        ]:
            first = _send(client, source, 'pull_request', action, item).raise_for_status().json()
            assert not first['duplicate']
            assert _send(client, source, 'pull_request', action, item).json() == first | {'duplicate': True}
            record = _records(client)[0]
            assert record['trace_id'] == first['trace_id'] and record['type'] == expected
            assert record['actor'] == 'bob' and record['data']['author'] == 'alice'
            assert record['data']['pull_request']['html_url'] == _PR['html_url']
            assert record['data']['action'] == action and record['occurred_at'] == item[time_field]
            assert record['status'] == 'unmatched'


_ISSUE = {'id': 31, 'number': 8, 'title': '存档丢失', 'user': {'login': 'carol'},
          'html_url': 'https://git.example/lab/game/issues/8', 'created_at': '2026-12-09T10:00:00Z',
          'updated_at': '2026-12-10T10:00:00Z', 'assignee': {'login': 'dave'},
          'assignees': [{'login': 'dave'}, {'login': 'eve'}]}


def test_issue_assignees_are_current_snapshot(serve, tmp_path):
    """指派取当前完整列表而非兼容首项，区分同秒不同快照，不猜测本次新增人。"""
    with serve() as client:
        _login(client, tmp_path)
        source = _create(client)
        for kind, action, item, expected, accounts in [
            ('issues', 'opened', _ISSUE | {'assignees': None}, 'gitea.issue.opened', []),
            ('issue_assign', 'assigned', _ISSUE, 'gitea.issue.assigned', ['dave', 'eve']),
            ('issue_assign', 'assigned', _ISSUE | {'assignees': [{'login': 'eva'}]}, 'gitea.issue.assigned', ['eva']),
            ('issues', 'closed', _ISSUE, 'gitea.issue.closed', ['dave', 'eve']),
        ]:
            receipt = _send(client, source, kind, action, item).raise_for_status().json()
            assert not receipt['duplicate']
            assert _send(client, source, kind, action, item).json()['duplicate']
            record = _records(client)[0]
            assert record['type'] == expected and record['status'] == 'unmatched'
            assert record['data']['author'] == 'carol' and record['data']['assignees'] == accounts
            assert record['data']['issue']['number'] == 8
            assert 'assignee' not in record['data']['issue']


_EXAMPLES = '/api/admin/rules/gitea'


def test_lifecycle_bindings(serve, tmp_path):
    """七种示例分别启用，只有来源、仓库和接收端都绑定才可启用，YAML 与审计可核查。"""
    with _receiver() as (url, received), serve() as client:
        assert client.get(_EXAMPLES).status_code == 401
        _login(client, tmp_path)
        examples = client.get(_EXAMPLES).raise_for_status().json()
        assert {entry['name'] for entry in examples} == {
            'PR 创建', 'PR 关闭', 'PR 重新打开', 'PR 合并', 'Issue 创建', 'Issue 关闭', 'Issue 指派'}
        assert all(not entry['rule']['enabled'] and not entry['rule']['channel_id'] for entry in examples)
        form = {'enabled': True, 'source_id': _create(client), 'repository': 'lab/game',
                'channel_id': _channel(client, url, auth='bearer', token='example-channel')}
        path = _EXAMPLES + '/gitea.issue.assigned'
        for invalid in [{'repository': ' '}, {'source_id': 'missing'}, {'channel_id': 'missing'},
                        {'url': url}, {'enabled': 'true'}]:
            assert client.put(path, json=form | invalid).status_code == 422
        assert client.put(_EXAMPLES + '/gitea.issue.deleted', json=form).status_code == 422
        for enabled in (True, False):
            form['enabled'] = enabled
            assert client.put(path, json=form).raise_for_status().json() == form
            config = (tmp_path / 'config/gateway.yaml').read_text()
            saved = client.get(_EXAMPLES).raise_for_status().json()
            assert {item['type']: item['rule'] for item in saved if item['rule']['channel_id']} == (
                yaml.safe_load(config)['gitea_rules']) == {'gitea.issue.assigned': form}
        audit = client.get('/api/admin/audit').raise_for_status()
        assert [row['action'] for row in audit.json()[:2]] == ['rule.disable', 'rule.enable']
        for secret in (_SECRET, 'example-channel'):
            assert secret not in config + audit.text
        assert not received


def test_enabled_examples_send_only_the_matching_message(serve, tmp_path):
    """从关闭到逐项启用，真实请求能追溯且含准确动作、操作人、单号与链接；错配不误发。"""
    with _receiver() as (url, received), serve() as client:
        _login(client, tmp_path)
        source = _create(client)
        binding = {'enabled': True, 'source_id': source, 'repository': 'lab/game', 'channel_id': _channel(client, url)}
        cases = [
            ('pull_request', 'opened', _PR, 'gitea.pull_request.opened', 'PR 创建'),
            ('pull_request', 'closed', _PR, 'gitea.pull_request.closed', 'PR 关闭'),
            ('pull_request', 'reopened', _PR, 'gitea.pull_request.reopened', 'PR 重新打开'),
            ('pull_request', 'closed', _PR | {'merged': True}, 'gitea.pull_request.merged', 'PR 合并'),
            ('issues', 'opened', _ISSUE, 'gitea.issue.opened', 'Issue 创建'),
            ('issues', 'closed', _ISSUE, 'gitea.issue.closed', 'Issue 关闭'),
            ('issue_assign', 'assigned', _ISSUE, 'gitea.issue.assigned', 'Issue 指派'),
        ]
        for kind, action, item, event_type, name in cases:
            _send(client, source, kind, action, item | {'id': 30}).raise_for_status()
            assert _records(client)[0]['status'] == 'unmatched'
            client.put(f'{_EXAMPLES}/{event_type}', json=binding).raise_for_status()
            trace = _send(client, source, kind, action, item).raise_for_status().json()['trace_id']
            task = _wait_task(client, trace, 'success')
            record = _records(client)[0]
            assert record['status'] == 'matched' and name in record['reason']
            message = received[-1][2]['message']
            assert message == task['message'] and received[-1][2]['delivery_id'] == task['delivery_id']
            for text in (name, 'bob', 'lab/game', f"#{item['number']}", item['title'], item['html_url']):
                assert text in message
            if name == 'Issue 指派':
                assert '当前被指派人：dave、eve' in message
            if name == 'Issue 关闭':
                assert '创建人：carol' in message
        for kind, action, item in [
            ('pull_request', 'merged', _PR), ('pull_request', 'closed', _PR | {'merged': 'false'}),
            ('pull_request', 'closed', _PR | {'merged': None}), ('pull_request', 'edited', _PR),
            ('issues', 'assigned', _ISSUE), ('issue_assign', 'unassigned', _ISSUE),
            ('issue_assign', 'closed', _ISSUE), ('issues', 'reopened', _ISSUE),
        ]:
            assert _send(client, source, kind, action, item).status_code == 422
        other = _create(client, '另一实例')
        _send(client, other, 'issues', 'closed', _ISSUE).raise_for_status()
        assert _records(client)[0]['status'] == 'unmatched'
        assert len(received) == len(cases) == len(client.get('/api/admin/deliveries').json())


def test_enable_assignment_in_browser(serve, tmp_path):
    """在后台启用 Issue 指派，刷新保留绑定，可核对真实通知、快照字段和链接。"""
    with _receiver() as (url, received), serve() as client, sync_playwright() as playwright:
        _login(client, tmp_path)
        source, channel = _create(client), _channel(client, url)
        browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
        page = browser.new_page(viewport={'width': 390, 'height': 844})
        page.goto(str(client.base_url))
        page.get_by_label('管理员账号').fill(_ACCOUNT['username'])
        page.get_by_label('密码', exact=True).fill(_ACCOUNT['password'])
        page.get_by_role('button', name='登录', exact=True).click()
        page.get_by_role('link', name='通知规则').click(timeout=4000)
        choice = page.get_by_label('PR 与 Issue 示例')
        choice.select_option(label='Issue 指派', timeout=4000)
        expect(page.get_by_label('启用示例')).not_to_be_checked()
        expect(page.get_by_label('通知渠道')).to_have_value('')
        page.get_by_label('来源实例').select_option(source)
        page.get_by_label('绑定仓库').fill('lab/game')
        page.get_by_label('通知渠道').select_option(channel)
        page.get_by_label('启用示例').check()
        page.get_by_role('button', name='保存示例').click()
        expect(page.get_by_text('示例已保存')).to_be_visible()
        page.reload()
        choice.select_option(value='gitea.issue.assigned')
        expect(page.get_by_label('启用示例')).to_be_checked()
        expect(page.get_by_label('通知渠道')).to_have_value(channel)
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        trace = _send(client, source, 'issue_assign', 'assigned', _ISSUE).raise_for_status().json()['trace_id']
        _wait_task(client, trace, 'success')
        assert _ISSUE['html_url'] in received[0][2]['message']
        page.get_by_role('link', name='事件记录').click()
        page.get_by_text('查看详情', exact=True).click()
        expect(page.get_by_text('命中Issue 指派')).to_be_visible()
        expect(page.get_by_text('当前被指派人：dave、eve')).to_be_visible()
        expect(page.get_by_text('业务字段')).to_be_visible()
        assert 'undefined' not in page.content()
        browser.close()
