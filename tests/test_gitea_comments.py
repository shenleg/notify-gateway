"""以虚构的 Gitea 28.1.0 评论报文验证接收、动态个人目标及 SMTP 投递。"""

import os
import time

import yaml
from playwright.sync_api import expect, sync_playwright

from test_channels import _create as _channel, _receiver
from test_delivery import _wait_task
from test_gitea_personal import _REVIEW_COMMENT, _review
from test_smtp import _form, _mailbox
from test_sources import _ACCOUNT, _SECRET, _create, _login, _push, _records


_REPO = {'id': 7, 'full_name': 'lab/game'}
_PERSON = {'id': 11, 'login': 'owner'}
_ISSUE = {'id': 31, 'number': 8, 'title': '存档丢失', 'user': _PERSON,
          'html_url': 'https://git.example/lab/game/issues/8'}
_PR = _ISSUE | {'id': 32, 'html_url': 'https://git.example/lab/game/pulls/8'}


def _comment(client, source, kind, body, *, comment_id=51, action='created'):
    """向 source 发送签名普通评论；kind 区分 Issue/PR，其余参数覆盖评论正文、记录 ID 和操作；网络错误透传。"""
    is_pull = kind == 'pull_request_comment'
    payload = {'repository': _REPO, 'sender': {'id': 12, 'login': 'bob'}, 'action': action,
               'issue': _ISSUE, 'is_pull': is_pull,
               'comment': {'id': comment_id, 'body': body, 'created_at': '2026-12-10T10:30:00Z'}}
    if is_pull:
        payload['pull_request'] = _PR
    return _push(client, source, payload=payload, headers={
        'X-Gitea-Event-Type': kind, 'X-Gitea-Event': 'issue_comment',
    })


def test_native_comment_routing(serve, tmp_path):
    """相同的兼容分组不合并 Issue/PR；只接受新评论，换投递 UUID 重投仍为同一事件。"""
    with serve() as client:
        _login(client, tmp_path)
        source = _create(client)
        for kind, event_type in [('issue_comment', 'gitea.issue.comment'),
                                 ('pull_request_comment', 'gitea.pull_request.comment')]:
            first = _comment(client, source, kind, '请 @alice、@bob、@alice 核对').raise_for_status().json()
            assert not first['duplicate']
            assert _comment(client, source, kind, '请 @alice、@bob、@alice 核对').json() == first | {'duplicate': True}
            record = next(row for row in _records(client) if row['trace_id'] == first['trace_id'])
            assert record['type'] == event_type and record['actor'] == 'bob'
            assert record['data']['mentions'] == ['alice', 'bob']
            assert record['data']['comment']['body'] == '请 @alice、@bob、@alice 核对'
            assert record['occurred_at'] == '2026-12-10T10:30:00Z'
            for action in ('edited', 'deleted', 'reviewed'):
                assert _comment(client, source, kind, '@alice', action=action).status_code == 422
        assert _comment(client, source, 'pull_request_review_comment', '@alice').status_code == 422


def test_comment_example_in_browser(serve, tmp_path):
    """启用两条例子后仅发给明确点名的人，SMTP 与后台记录可交叉核对。"""
    with _mailbox() as (port, received), _receiver() as (url, requests), serve() as client, sync_playwright() as playwright:
        _login(client, tmp_path)
        source = _create(client)
        webhook = _channel(client, url)
        channel = client.post('/api/admin/channels', json=_form(port)).raise_for_status().json()['id']
        for account in ('owner', 'bob', 'alice', 'carol', 'ops'):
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
        cases = [('Issue 评论提及', 'issue_comment'), ('PR 评论提及', 'pull_request_comment')]
        for index, (name, _) in enumerate(cases, 1):
            page.get_by_label('选择规则示例').select_option(label=name, timeout=4000)
            card = page.get_by_role('group', name=f'第 {index} 条规则')
            expect(card.get_by_label('启用此规则')).not_to_be_checked()
            expect(card.get_by_label('动态账号字段')).to_have_value('data.mentions')
            expect(card.get_by_label('包含操作人')).not_to_be_checked()
            card.get_by_label('规则来源').select_option(source)
            card.get_by_label('组合条件（JSON）').fill('{"field":"repository","op":"eq","value":"lab/game"}')
            card.get_by_role('checkbox', name='邮件').check()
            page.get_by_role('button', name='完成编辑').click()
        save = page.get_by_role('button', name='保存路由规则')
        save.click()
        expect(page.get_by_text('路由规则已保存')).to_be_visible()
        _comment(client, source, 'issue_comment', '@alice', comment_id=40).raise_for_status()
        assert _records(client)[0]['status'] == 'unmatched'
        assert not received
        for index in (1, 2):
            page.get_by_role('button', name=f'第 {index} 条规则设置：').click()
            page.get_by_role('group', name=f'第 {index} 条规则').get_by_label('启用此规则').check()
            page.get_by_role('button', name='完成编辑').click()
        save.click()
        expect(page.get_by_text('路由规则已保存')).to_be_visible()
        page.reload()
        for index in (1, 2):
            page.get_by_role('button', name=f'第 {index} 条规则设置：').click()
            expect(page.get_by_label('启用此规则', exact=True)).to_be_checked()
            page.get_by_role('button', name='完成编辑').click()
        rules = client.get('/api/admin/rules').raise_for_status().json()
        config = (tmp_path / 'config/gateway.yaml').read_text()
        audit = client.get('/api/admin/audit').raise_for_status()
        assert rules == yaml.safe_load(config)['rules']
        assert all(r['enabled'] and r['source_id'] == source and r['channel_ids'] == [channel] for r in rules)
        assert client.put('/api/admin/rules', json=[rules[0] | {'channel_ids': [webhook]}, rules[1]]).status_code == 422
        assert client.put('/api/admin/rules', json=[rules[0] | {'targets': []}, rules[1]]).status_code == 422
        assert [row['action'] for row in audit.json()[:2]] == ['rules.update', 'rules.update']
        assert _SECRET not in config + audit.text

        for index, (name, kind) in enumerate(cases):
            quiet = '请原作者核对；写给 owner@example.test 或 @ops/team，文档里有 ` @owner `。'
            quiet_trace = _comment(client, source, kind, quiet, comment_id=60 + index).raise_for_status().json()['trace_id']
            record = next(row for row in _records(client) if row['trace_id'] == quiet_trace)
            assert record['data']['mentions'] == []
            assert '动态字段没有来源账号' in record['reason']
            assert client.get('/api/admin/deliveries', params={'trace_id': quiet_trace}).json() == []

            body = '请 @alice、@carol 和 @alice 检查 <存档>；@bob 只是操作人。'
            trace = _comment(client, source, kind, body, comment_id=70 + index).raise_for_status().json()['trace_id']
            deadline = time.monotonic() + 5  # 等待两封独立邮件投递完成。
            while time.monotonic() < deadline:
                tasks = client.get('/api/admin/deliveries', params={'trace_id': trace}).raise_for_status().json()
                if len(tasks) == 2 and all(task['status'] == 'success' for task in tasks):
                    break
                time.sleep(0.03)
            assert len(tasks) == 2 and all(task['status'] == 'success' for task in tasks)
            assert {task['address'] for task in tasks} == {'alice@example.test', 'carol@example.test'}
            assert '已排除操作人' in _records(client)[0]['reason']
            emails = received[index * 2:(index + 1) * 2]
            assert {str(mail['To']) for _, _, mail in emails} == {'alice@example.test', 'carol@example.test'}
            for _, recipients, mail in emails:
                assert [r.lower() for r in recipients] == [f"to:<{mail['To']}>"]
                assert mail['Subject'] == name
                assert body in mail.get_body(('plain',)).get_content()
                assert '&lt;存档&gt;' in mail.get_body(('html',)).get_content()
        assert len(received) == 4 and not requests

        # 两类规则同时启用，且评审正文故意点名另一人，才能确认不是偶然没有串发。
        page.get_by_text('从示例创建', exact=True).click()
        page.get_by_label('选择规则示例').select_option(label='评审仅评论', timeout=4000)
        review_card = page.get_by_role('group', name='第 3 条规则')
        expect(review_card.get_by_label('启用此规则')).not_to_be_checked()
        expect(review_card.get_by_label('动态账号字段')).to_have_value('data.author')
        review_card.get_by_label('规则来源').select_option(source)
        review_card.get_by_label('组合条件（JSON）').fill('{"field":"repository","op":"eq","value":"lab/game"}')
        review_card.get_by_role('checkbox', name='邮件').check()
        review_card.get_by_label('启用此规则').check()
        page.get_by_role('button', name='完成编辑').click()
        with page.expect_response(lambda response: response.request.method == 'PUT' and
                                  response.url.endswith('/api/admin/rules')) as saved:
            save.click()
        assert saved.value.ok
        review_body = '请 @alice 查看评审意见'
        reviewed = _review(client, source, _REVIEW_COMMENT, 'reviewed', pull_request=_PR, repository=_REPO,
                           review={'type': _REVIEW_COMMENT, 'content': review_body}).raise_for_status().json()
        commented = _comment(client, source, 'pull_request_comment', '请 @carol 查看', comment_id=90).raise_for_status().json()
        for receipt, address, subject in [(reviewed, 'owner@example.test', '评审仅评论'),
                                          (commented, 'carol@example.test', 'PR 评论提及')]:
            trace = receipt['trace_id']
            _wait_task(client, trace, 'success')
            tasks = client.get('/api/admin/deliveries', params={'trace_id': trace}).raise_for_status().json()
            assert [(task['address'], task['subject']) for task in tasks] == [(address, subject)]
        assert [(str(mail['To']), str(mail['Subject'])) for _, _, mail in received[4:]] == [
            ('owner@example.test', '评审仅评论'), ('carol@example.test', 'PR 评论提及')]
        assert review_body in received[4][2].get_body(('plain',)).get_content()
        assert not requests
        browser.close()
