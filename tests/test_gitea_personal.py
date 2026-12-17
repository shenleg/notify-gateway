"""通过签名 HTTP、管理后台与受控 SMTP 验证 Gitea 个人提醒。"""

import os

import yaml
from playwright.sync_api import expect, sync_playwright

from test_delivery import _wait_task
from test_gitea_lifecycle import _ISSUE, _PR, _REPO, _send
from test_smtp import _form, _mailbox
from test_sources import _ACCOUNT, _SECRET, _create, _login, _push, _records


_REVIEW_REQUEST = 'pull_request_review_request'
_APPROVED = 'pull_request_review_approved'
_REJECTED = 'pull_request_review_rejected'
_REVIEW_COMMENT = 'pull_request_review_comment'


def _review(client, source, exact, action, **fields):
    """向 source 发送虚构原生 PR payload，可替换 fields；返回 HTTP 响应，网络异常透传。"""
    group = {_APPROVED: 'pull_request_approved', _REJECTED: 'pull_request_rejected',
             _REVIEW_COMMENT: 'pull_request_comment'}.get(exact, 'pull_request')
    return _push(client, source, payload={'repository': _REPO, 'sender': {'login': 'bob'},
        'action': action, 'pull_request': _PR, **fields}, headers={
            'X-Gitea-Event-Type': exact, 'X-Gitea-Event': group})


def test_review_operations_are_distinct(serve, tmp_path):
    """精确类型与动作决定评审含义，不混同评论或把评审者当作新请求目标。"""
    with serve() as client:
        _login(client, tmp_path)
        source = _create(client)
        reviewer = {'id': 24, 'login': 'dave'}
        cases = [(_REVIEW_REQUEST, 'review_requested', 'review_requested'),
                 (_REVIEW_REQUEST, 'review_request_removed', 'review_request_removed'),
                 (_APPROVED, 'reviewed', 'review_approved'), (_REJECTED, 'reviewed', 'review_rejected'),
                 (_REVIEW_COMMENT, 'reviewed', 'review_comment'),
                 (_REVIEW_REQUEST, 'review_requested', 'review_requested')]
        receipts = []
        for exact, action, operation in cases:
            fields = {'requested_reviewer': reviewer} if exact == _REVIEW_REQUEST else {
                'requested_reviewer': {'login': 'bob'}, 'review': {'type': exact, 'content': '评审意见'}}
            receipt = _review(client, source, exact, action, **fields).raise_for_status().json()
            receipts.append(receipt['trace_id'])
            assert receipt['duplicate'] is False
            record = next(row for row in _records(client) if row['trace_id'] == receipt['trace_id'])
            assert record['type'] == 'gitea.pull_request.' + operation
            assert record['occurred_at'] is None and record['data']['author'] == 'alice'
            assert record['data'].get('reviewer') == ('dave' if operation == 'review_requested' else None)
            if exact != _REVIEW_REQUEST:
                assert record['data']['review']['content'] == '评审意见'
        assert len(set(receipts)) == len(cases)
        for exact, action, fields in [
            (_REVIEW_REQUEST, 'reviewed', {'requested_reviewer': reviewer}),
            (_REVIEW_REQUEST, 'review_requested', {}),
            (_APPROVED, 'created', {'review': {'type': _APPROVED, 'content': ''}}),
            (_APPROVED, 'reviewed', {'review': {'type': _REJECTED, 'content': ''}}),
            ('pull_request_comment', 'created', {'review': {'type': _REVIEW_COMMENT, 'content': ''}}),
        ]:
            assert _review(client, source, exact, action, **fields).status_code == 422
        assert len(_records(client)) == len(cases)


def test_configure_and_deliver_personal_examples(serve, tmp_path):
    """浏览器绑定关闭的示例，启用后 SMTP 只收到匹配身份的逐人提醒。"""
    with _mailbox() as (port, received), serve() as client, sync_playwright() as playwright:
        _login(client, tmp_path)
        source = _create(client)
        mail = client.post('/api/admin/channels', json=_form(port)).raise_for_status().json()['id']
        for account in ('alice', 'bob', 'carol', 'dave'):
            client.post('/api/admin/people', json={'name': account, 'email': f'{account}@example.test',
                'accounts': [{'source_id': source, 'account': account}]}).raise_for_status()

        browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
        page = browser.new_page()
        page.goto(str(client.base_url))
        page.get_by_label('管理员账号').fill(_ACCOUNT['username'])
        page.get_by_label('密码', exact=True).fill(_ACCOUNT['password'])
        page.get_by_role('button', name='登录', exact=True).click()
        page.get_by_role('link', name='通知规则').click()
        page.get_by_text('从示例创建', exact=True).click()
        examples = [('请求评审', 'data.reviewer'), ('评审批准', 'data.author'), ('评审要求修改', 'data.author'),
                    ('评审仅评论', 'data.author'), ('Issue 指派个人提醒', 'data.assignees'),
                    ('Issue 关闭个人提醒', 'data.author')]
        for i, (name, target) in enumerate(examples, 1):
            page.get_by_label('选择规则示例').select_option(label=name, timeout=4000)
            card = page.get_by_role('group', name=f'第 {i} 条规则')
            expect(card.get_by_label('启用此规则')).not_to_be_checked()
            expect(card.get_by_label('动态账号字段')).to_have_value(target)
            expect(card.get_by_label('包含操作人')).not_to_be_checked()
            card.get_by_label('规则来源').select_option(source)
            card.get_by_label('组合条件（JSON）').fill('{"field":"repository","op":"eq","value":"lab/game"}')
            card.get_by_role('checkbox', name='邮件').check()
            page.get_by_role('button', name='完成编辑').click()
        save = page.get_by_role('button', name='保存路由规则')
        save.click()
        expect(page.get_by_text('路由规则已保存')).to_be_visible()
        reviewer = {'id': 24, 'login': 'dave'}
        _review(client, source, _REVIEW_REQUEST, 'review_requested', requested_reviewer=reviewer).raise_for_status()
        assert _records(client)[0]['status'] == 'unmatched' and not received

        for i in range(1, len(examples) + 1):
            page.get_by_role('button', name=f'第 {i} 条规则设置：').click()
            page.get_by_role('group', name=f'第 {i} 条规则').get_by_label('启用此规则').check()
            page.get_by_role('button', name='完成编辑').click()
        save.click()
        expect(page.get_by_text('路由规则已保存')).to_be_visible()
        page.reload()
        page.get_by_role('button', name='第 1 条规则设置：').click()
        expect(page.get_by_role('group', name='第 1 条规则').get_by_label('启用此规则')).to_be_checked()
        config = (tmp_path / 'config/gateway.yaml').read_text()
        rules = client.get('/api/admin/rules').raise_for_status().json()
        assert rules == yaml.safe_load(config)['rules']
        assert all(rule['enabled'] and rule['channel_ids'] == [mail] for rule in rules)
        audit = client.get('/api/admin/audit').raise_for_status()
        assert [row['action'] for row in audit.json()[:2]] == ['rules.update', 'rules.update']
        assert _SECRET not in config + audit.text

        calls = [(_review(client, source, _REVIEW_REQUEST, 'review_requested', requested_reviewer=reviewer),
                  'dave', '请求评审')]
        # 独立请求可能先于 opened 到达；创建快照不能再提醒已列出的个人或团队。
        _review(client, source, 'pull_request', 'opened', pull_request=_PR | {
            'requested_reviewers': [reviewer, {'id': 25, 'login': 'carol'}],
            'requested_reviewers_teams': [{'id': 3, 'name': 'maintainers'}]}).raise_for_status()
        _review(client, source, _REVIEW_REQUEST, 'review_request_removed', requested_reviewer=reviewer).raise_for_status()
        _review(client, source, _REVIEW_REQUEST, 'review_requested', requested_reviewer={'login': 'bob'}).raise_for_status()
        records = _records(client)
        assert next(row for row in records if row['type'] == 'gitea.pull_request.opened')['status'] == 'unmatched'
        assert next(row for row in records if row['type'] == 'gitea.pull_request.review_request_removed')['status'] == 'unmatched'
        for exact, subject in [(_APPROVED, '评审批准'), (_REJECTED, '评审要求修改'), (_REVIEW_COMMENT, '评审仅评论')]:
            calls.append((_review(client, source, exact, 'reviewed', requested_reviewer={'login': 'bob'},
                                  review={'type': exact, 'content': '这里需要检查存档'}), 'alice', subject))
        # 首个账号无映射，不可退回兼容 assignee；操作人也不能收到自己的动态提醒。
        calls.extend([(_send(client, source, 'issue_assign', 'assigned', _ISSUE | {'assignee': {'login': 'alice'},
                        'assignees': [{'login': 'eve'}, {'login': 'dave'}, {'login': 'bob'}]}),
                       'dave', 'Issue 指派个人提醒'),
                      (_send(client, source, 'issues', 'closed', _ISSUE), 'carol', 'Issue 关闭个人提醒')])
        for response, _, _ in calls:
            _wait_task(client, response.raise_for_status().json()['trace_id'], 'success')
        assert sorted((str(message['To']), str(message['Subject'])) for _, _, message in received) == sorted(
            (f'{account}@example.test', subject) for _, account, subject in calls)
        for _, envelope, message in received:
            assert [item.lower() for item in envelope] == [f'to:<{message["To"]}>']
            assert 'https://git.example/lab/game/' in message.get_body(('plain',)).get_content()
        assignment = calls[-2][0].json()['trace_id']
        timeline = client.get(f'/api/admin/events/{assignment}/timeline').raise_for_status().json()
        assert 'eve：来源账号未映射' in timeline['rule']['reason']
        assert 'bob：已排除操作人' in timeline['rule']['reason']
        assert len(timeline['deliveries']) == 1 and timeline['deliveries'][0]['attempts']
        browser.close()
