"""用 Gitea 28.1.0 原生字段构造虚构样例，核对生命周期事件、规则和实际通知。"""

import os

import yaml
from playwright.sync_api import expect, sync_playwright

from test_channels import _create as _channel, _receiver
from test_delivery import _wait_task
from test_sources import _ACCOUNT, _SECRET, _create, _login, _push, _records


_REPO = {'id': 7, 'full_name': 'lab/game', 'default_branch': 'main'}
_PR = {'id': 31, 'number': 9, 'title': '修复存档', 'user': {'login': 'alice'},
       'html_url': 'https://git.example/lab/game/pulls/9', 'merged': False,
       'head': {'ref': 'feature/save'}, 'base': {'ref': 'release/1.x'},
       'created_at': '2026-12-10T10:00:00Z', 'updated_at': '2026-12-10T11:00:00Z'}
# 源分支删除后，Gitea 用内部 PR ref 指向提交，但 label 仍保留真实分支名。
_MERGED = _PR | {'merged': True, 'head': {'ref': 'refs/pull/9/head', 'label': 'feature/save'}}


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
        merged = _MERGED | {'merged_at': '2026-12-10T12:00:00Z', 'merge_commit_sha': 'c' * 40}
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
            assert record['data']['pull_request']['source_branch'] == 'feature/save'
            assert record['data']['pull_request']['target_branch'] == 'release/1.x'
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


_RULES = '/api/admin/rules'
_TEMPLATES = '/api/admin/templates'


def _route(kind, source, channel, *, enabled=True):
    """生成绑定来源和渠道的通用规则；enabled 决定是否参与匹配，不修改配置。"""
    template = kind.replace('.', '-').replace('_', '-')
    return {'id': template, 'enabled': enabled, 'source_id': source, 'event_type': kind,
            'conditions': {'field': 'repository', 'op': 'eq', 'value': 'lab/game'},
            'channel_ids': [channel], 'template_id': template, 'stop': False}


def test_pr_template_with_missing_branch(serve, tmp_path):
    """源 ref 只有内部引用时不冒充源分支；有值的另一侧仍可单独渲染。"""
    with serve() as client:
        _login(client, tmp_path)
        source = _create(client)
        item = _MERGED | {'head': {'ref': 'refs/pull/9/head', 'label': ''}}
        trace = _send(client, source, 'pull_request', 'closed', item).raise_for_status().json()['trace_id']
        template = next(row for row in client.get(_TEMPLATES).json() if row['id'] == 'gitea-pull-request-merged')
        preview = client.post(_TEMPLATES + '/preview', json={'trace_id': trace, 'draft': {'body': template['body']}})
        body = preview.raise_for_status().json()['messages']['webhook']['body']
        assert '目标分支：release/1.x' in body and '源分支' not in body and 'refs/pull/' not in body


def test_lifecycle_bindings(serve, tmp_path):
    """生命周期和个人提醒模板均可预览，表单与 YAML 一致，且有审计、无凭据外泄。"""
    with _receiver() as (url, received), serve() as client:
        assert client.get(_RULES).status_code == 401
        _login(client, tmp_path)
        templates = client.get(_TEMPLATES).raise_for_status().json()
        examples = [entry for entry in templates if entry.get('event_type') and entry['id'] != 'gitea-push']
        assert {entry['name'] for entry in examples} == {
            'PR 创建', 'PR 关闭', 'PR 重新打开', 'PR 合并', 'Issue 创建', 'Issue 关闭', 'Issue 指派',
            '请求评审', '评审批准', '评审要求修改', '评审仅评论', 'Issue 指派个人提醒', 'Issue 关闭个人提醒',
            'Issue 评论提及', 'PR 评论提及'}
        assert client.get(_RULES).raise_for_status().json() == []
        source = _create(client)
        channel = _channel(client, url, auth='bearer', token='example-channel')
        form = _route('gitea.issue.assigned', source, channel)
        for invalid in [{'conditions': {'field': 'repository', 'op': '???'}}, {'source_id': 'missing'},
                        {'channel_ids': ['missing']}, {'url': url}, {'enabled': 'true'},
                        {'event_type': 'gitea.issue.deleted'}]:
            assert client.put(_RULES, json=[form | invalid]).status_code == 422
        for enabled in (True, False):
            form['enabled'] = enabled
            assert client.put(_RULES, json=[form]).raise_for_status().json() == [form]
            config = (tmp_path / 'config/gateway.yaml').read_text()
            assert client.get(_RULES).raise_for_status().json() == yaml.safe_load(config)['rules'] == [form]
        audit = client.get('/api/admin/audit').raise_for_status()
        assert [row['action'] for row in audit.json()[:2]] == ['rules.update', 'rules.update']
        for secret in (_SECRET, 'example-channel'):
            assert secret not in config + audit.text
        for template in examples:
            preview = client.post(_TEMPLATES + '/preview', json={
                'sample': template['id'], 'draft': {'body': template['body']},
            }).raise_for_status().json()
            if template.get('target_field') == 'data.mentions':
                assert '请 @bob 核对存档' in preview['messages']['webhook']['body']
            else:
                assert template['name'] in preview['messages']['webhook']['body']
        assert not received


def test_enabled_examples_send_only_the_matching_message(serve, tmp_path):
    """从关闭到逐项启用，真实请求能追溯且含准确动作、操作人、单号与链接；错配不误发。"""
    with _receiver() as (url, received), serve() as client:
        _login(client, tmp_path)
        source = _create(client)
        channel = _channel(client, url)
        rules = []
        cases = [
            ('pull_request', 'opened', _PR, 'gitea.pull_request.opened', 'PR 创建'),
            ('pull_request', 'closed', _PR, 'gitea.pull_request.closed', 'PR 关闭'),
            ('pull_request', 'reopened', _PR, 'gitea.pull_request.reopened', 'PR 重新打开'),
            ('pull_request', 'closed', _MERGED, 'gitea.pull_request.merged', 'PR 合并'),
            ('issues', 'opened', _ISSUE, 'gitea.issue.opened', 'Issue 创建'),
            ('issues', 'closed', _ISSUE, 'gitea.issue.closed', 'Issue 关闭'),
            ('issue_assign', 'assigned', _ISSUE, 'gitea.issue.assigned', 'Issue 指派'),
        ]
        for kind, action, item, event_type, name in cases:
            rules.append(_route(event_type, source, channel, enabled=False))
            client.put(_RULES, json=rules).raise_for_status()
            _send(client, source, kind, action, item | {'id': 30}).raise_for_status()
            assert _records(client)[0]['status'] == 'unmatched'
            rules[-1]['enabled'] = True
            duplicate = rules[-1] | {'id': rules[-1]['id'] + '-alternate'}
            client.put(_RULES, json=[*rules, duplicate]).raise_for_status()
            trace = _send(client, source, kind, action, item).raise_for_status().json()['trace_id']
            task = _wait_task(client, trace, 'success')
            record = _records(client)[0]
            assert record['status'] == 'matched' and rules[-1]['id'] in record['reason']
            assert '重复通知已合并' in record['reason']
            message = received[-1][2]['message']
            assert message == task['message'] and received[-1][2]['delivery_id'] == task['delivery_id']
            for text in (name, 'bob', 'lab/game', f"#{item['number']}", item['title'], item['html_url']):
                assert text in message
            if kind == 'pull_request':
                assert '源分支：feature/save\n目标分支：release/1.x' in message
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
        page.get_by_text('从示例创建', exact=True).click()
        choice = page.get_by_label('选择规则示例')
        choice.select_option(label='Issue 指派', timeout=4000)
        card = page.get_by_role('group', name='第 1 条规则')
        expect(card.get_by_label('启用此规则')).not_to_be_checked()
        expect(card.get_by_label('规则来源')).to_have_value('')
        card.get_by_label('规则来源').select_option(source)
        card.get_by_label('组合条件（JSON）').fill('{"field":"repository","op":"eq","value":"lab/game"}')
        channel_name = client.get('/api/admin/channels').raise_for_status().json()[0]['name']
        checkbox = card.get_by_role('checkbox', name=channel_name)
        expect(checkbox).not_to_be_checked()
        checkbox.check()
        card.get_by_label('启用此规则').check()
        page.get_by_role('button', name='完成编辑').click()
        page.get_by_role('button', name='保存路由规则').click()
        expect(page.get_by_text('路由规则已保存')).to_be_visible()
        page.reload()
        page.get_by_role('button', name='第 1 条规则设置：').click()
        expect(card.get_by_label('启用此规则')).to_be_checked()
        expect(checkbox).to_be_checked()
        page.get_by_role('button', name='完成编辑').click()
        assert client.get(_RULES).raise_for_status().json() == [_route('gitea.issue.assigned', source, channel)]
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        trace = _send(client, source, 'issue_assign', 'assigned', _ISSUE).raise_for_status().json()['trace_id']
        _wait_task(client, trace, 'success')
        assert _ISSUE['html_url'] in received[0][2]['message']
        page.get_by_role('link', name='事件记录').click()
        page.get_by_role('button', name='查看详情：').click()
        expect(page.get_by_role('list', name='规则处理结果').get_by_text('gitea-issue-assigned · 已匹配')).to_be_visible()
        expect(page.get_by_text('当前被指派人：dave、eve')).to_be_visible()
        expect(page.get_by_text('业务字段')).to_be_visible()
        assert 'undefined' not in page.content()
        browser.close()
