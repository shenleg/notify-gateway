"""在回环网络上联合验收评审通知、局部恢复与历史事件重放。"""

import time
from collections import Counter
from datetime import datetime

import yaml

from test_inbound import _NEW, _report
from test_nwt import NWT, TOKEN, _add, _member, _native, _settled, _user_ack
from test_smtp import _form, _local_tls, _mailbox
from test_sources import _SOURCES, _login

_ADMIN = '/api/admin'
_DELIVERIES = f'{_ADMIN}/deliveries'
_PEOPLE = f'{_ADMIN}/people'
_GROUPS = f'{_ADMIN}/group-chats'
_RULES = f'{_ADMIN}/rules'
_CHANNELS = f'{_ADMIN}/channels'


def _ack(method, path):
    """按 method/path 返回合成的内网通传输确认；未知操作返回 404，不代表实收。"""
    if (method, path) == ('POST', '/send/user'):
        return 200, _user_ack()
    if (method, path) == ('POST', '/send/group'):
        return 200, _user_ack(command=3011, recipients=[_member()])
    return 404, {}


def _configure(client, url, mail_form, *, bob_email='bob@example.test'):
    """以 client 保存双渠道评审策略，指定合成 url、mail_form 和 Bob 邮箱；HTTP 错误透传。"""
    source_form = _NEW | {'name': '评审系统', 'mapping': _NEW['mapping'] | {
        'types': {'requested': 'review.requested'}, 'fields': {
            'first': {'path': 'first'}, 'second': {'path': 'second'}, 'title': {'path': 'title'},
        },
    }}
    source = client.post(_SOURCES, json=source_form).raise_for_status().json()['id']
    nwt = _add(client, url, enabled=True)
    mail = client.post(_CHANNELS, json=mail_form).raise_for_status().json()['id']
    people = {}
    for account, address in [('alice', 'alice@example.test'), ('bob', bob_email)]:
        form = {'name': account, 'email': address, 'lan_account': f'user-{account}',
                'accounts': [{'source_id': source, 'account': account}]}
        person_id = client.post(_PEOPLE, json=form).raise_for_status().json()['id']
        people[account] = (person_id, form)
    client.put(_GROUPS, json=[{'alias': 'reviews', 'group_id': 'group-original'}]).raise_for_status()
    template = client.post(f'{_ADMIN}/templates', json={
        'name': '评审通知', 'body': '请评审 {{ data.title }}', 'subject': '评审：{{ data.title }}',
    }).raise_for_status().json()
    rules = [dict(id='review', source_id=source, event_type='review.requested', enabled=True,
                  channel_ids=[nwt, mail], template_id=template['id'], targets=[
                      {'kind': 'dynamic_person', 'field': 'data.first'},
                      {'kind': 'dynamic_person', 'field': 'data.second'},
                      {'kind': 'group_chat', 'alias': 'reviews'},
                  ])]
    client.put(_RULES, json=rules).raise_for_status()
    return source, nwt, mail, people, template


def _request_review(client, source, change):
    """向 source 上报两位评审人的 change 并返回追踪 ID；HTTP 错误透传。"""
    return _report(client, source, action='requested', operator='initiator', first='alice', second='bob',
                   title='<渲染器>', change_id=change).raise_for_status().json()['trace_id']


def _delivery_state(client, trace, count, ready):
    """轮询 trace 的 count 条任务，待 ready 谓词成立后返回；HTTP 错误或超时透传。"""
    deadline = time.monotonic() + 6  # 包含本地 TLS 握手和最短一秒自动重试。
    while time.monotonic() < deadline:
        tasks = client.get(_DELIVERIES, params={'trace_id': trace}).raise_for_status().json()
        if len(tasks) == count and ready(tasks):
            return tasks
        time.sleep(0.02)
    raise AssertionError(f'任务未达到预期状态：{tasks}')


def test_partial_review_delivery(serve, tmp_path, monkeypatch):
    """三条通知五个任务；仅失败邮件自动重试、人工补发，沿用原地址、内容和标识。"""
    auth = {'password': 'smtp-fixture-before'}
    rejected = []
    context = _local_tls(tmp_path, monkeypatch)

    def reject(message):
        """凭据修复前仅暂拒 Bob 的邮件，记录原始 MIME；不访问其他服务。"""
        if message['To'] == 'bob@example.test' and auth['password'] == 'smtp-fixture-before':
            rejected.append(message)
            return 451
        return None

    with (_native(_ack) as (url, requests),
          _mailbox(context, implicit=True, password=lambda: auth['password'], reject=reject) as (port, received),
          serve() as client):
        _login(client, tmp_path)
        form = _form(port, encryption='tls', auth='password', username='gateway', password=auth['password'])
        source, nwt, mail, people, template = _configure(client, url, form)
        client.put(f'{_ADMIN}/retry-policy', json={'intervals_seconds': [1]}).raise_for_status()
        trace = _request_review(client, source, 'review-1')
        tasks = _delivery_state(client, trace, 5, lambda rows: all(
            t['status'] not in ('pending', 'sending') and not t['next_retry_at'] for t in rows))
        targets = {task['target_id'] or task['address']: task for task in tasks}
        assert len({task['notification_id'] for task in tasks}) == 3
        for name in ('alice', 'bob'):
            assert targets[f'user-{name}']['notification_id'] == targets[f'{name}@example.test']['notification_id']
        assert Counter(t['status'] for t in tasks) == {'success': 1, 'failed': 1, 'transport_acknowledged': 3}
        failed = targets['bob@example.test']
        assert [a['status'] for a in failed['attempts']] == ['temporary', 'temporary']
        first, retry = failed['attempts']
        assert (datetime.fromisoformat(retry['started_at']) - datetime.fromisoformat(first['finished_at'])).total_seconds() >= 1
        assert len(rejected) == 2 and len(received) == 1
        expected_nwt = [('/send/user', 'user-alice'), ('/send/user', 'user-bob'), ('/send/group', 'group-original')]
        assert [(path, body.get('user_id', body.get('group_id'))) for _, path, _, body in requests] == expected_nwt
        assert all(headers['Authorization'] == f'Bearer {TOKEN}' and body['text'] == '请评审 <渲染器>'
                   for _, _, headers, body in requests)

        group = [{'alias': 'reviews', 'group_id': 'group-new'}]
        client.put(_GROUPS, json=group).raise_for_status()
        bob, person = people['bob']
        client.put(f'{_PEOPLE}/{bob}', json=person | {'email': 'bob-new@example.test'}).raise_for_status()
        client.put(f'{_ADMIN}/templates/{template["id"]}', json={
            'name': template['name'], 'body': '新模板 {{ data.title }}', 'subject': '新主题',
        }).raise_for_status()
        auth['password'] = 'smtp-fixture-after'
        channel = client.put(f'{_CHANNELS}/{mail}', json=form | auth | {
            'sender': 'gateway@rotated.example.test',
        }).raise_for_status().json()
        timeline_path = f'{_ADMIN}/events/{trace}/timeline'
        result = client.post(f'{_DELIVERIES}/resend', json={'trace_id': trace}).raise_for_status().json()
        assert result['queued'] == [failed['delivery_id']]
        assert {item['delivery_id'] for item in result['skipped']} == {t['delivery_id'] for t in tasks if t != failed}
        delivered = _settled(client, trace, 5)
        assert Counter(t['status'] for t in delivered) == {'success': 2, 'transport_acknowledged': 3}
        assert [t for t in delivered if t['delivery_id'] != failed['delivery_id']] == [t for t in tasks if t != failed]
        [retried] = [t for t in delivered if t['delivery_id'] == failed['delivery_id']]
        assert [a['status'] for a in retried['attempts']] == ['temporary', 'temporary', 'success']
        assert retried['address'] == retried['target'] == 'bob@example.test'
        assert retried['notification_id'] == failed['notification_id'] and retried['message'] == failed['message']
        assert client.get(_DELIVERIES, params={'trace_id': trace, 'target': 'bob@example.test'}).json() == [retried]
        assert client.get(timeline_path).raise_for_status().json()['deliveries'] == delivered
        assert len(received) == 2 and len(requests) == 3 and len(rejected) == 2
        for name, (_, envelope, message) in zip(('alice', 'bob'), received, strict=True):
            assert [item.lower() for item in envelope] == [f'to:<{name}@example.test>']
            assert str(message['To']) == f'{name}@example.test' and message['Cc'] is message['Bcc'] is None
            assert str(message['Subject']) == '评审：<渲染器>'
            assert '请评审 <渲染器>' in message.get_body(('plain',)).get_content()
            assert '请评审 &lt;渲染器&gt;' in message.get_body(('html',)).get_content()
        assert str(received[-1][2]['From']) == 'gateway@rotated.example.test'
        assert {str(msg['Message-ID']) for msg in [*rejected, received[-1][2]]} == {
            f'<{failed["delivery_id"]}@notify-gateway.invalid>'}
        config_text = (tmp_path / 'config/gateway.yaml').read_text()
        config = yaml.safe_load(config_text)
        assert config['channels'] == client.get(_CHANNELS).raise_for_status().json()
        assert channel in config['channels'] and nwt in {c['id'] for c in config['channels']}
        assert config['group_chats'] == client.get(_GROUPS).raise_for_status().json() == group
        assert config['people'] == client.get(_PEOPLE).raise_for_status().json()
        audit = client.get(f'{_ADMIN}/audit').raise_for_status()
        assert {'group_chats.update', 'person.update', 'template.update', 'channel_update', 'delivery.resend'} <= {
            entry['action'] for entry in audit.json() if entry['success']}
        for secret in ('smtp-fixture-before', auth['password'], TOKEN):
            assert secret not in config_text + audit.text + client.get(f'{_ADMIN}/config/export').raise_for_status().text


def test_review_replay_after_missing_email_is_mapped(serve, tmp_path):
    """修复缺失邮箱和群别名后，预览区分新目标和重复项，确认才实际投递。"""
    with _native(_ack) as (url, requests), _mailbox() as (port, received), serve() as client:
        _login(client, tmp_path)
        source, _, _, people, _ = _configure(client, url, _form(port), bob_email=None)
        trace = _request_review(client, source, 'review-with-missing-email')
        original = _settled(client, trace, 4)
        assert len({task['notification_id'] for task in original}) == 3
        timeline = f'{_ADMIN}/events/{trace}/timeline'
        assert 'bob 缺少邮箱' in client.get(timeline).raise_for_status().json()['rule']['reason']
        endpoint = f'{_ADMIN}/events/{trace}/replay'
        stale = client.post(endpoint + '/preview').raise_for_status().json()
        assert len(stale['tasks']) == 4 and all(task['potential_duplicate'] for task in stale['tasks'])
        bob, form = people['bob']
        client.put(f'{_PEOPLE}/{bob}', json=form | {'email': 'bob-fixed@example.test'}).raise_for_status()
        client.put(_GROUPS, json=[{'alias': 'reviews', 'group_id': 'group-new'}]).raise_for_status()
        assert client.post(endpoint + '/confirm', json={'preview_token': stale['preview_token']}).status_code == 409
        preview = client.post(endpoint + '/preview').raise_for_status().json()
        assert {task.get('target_id', task['address']): task['potential_duplicate'] for task in preview['tasks']} == {
            'user-alice': True, 'user-bob': True, 'alice@example.test': True,
            'bob-fixed@example.test': False, 'group-new': False,
        }
        assert _settled(client, trace, 4) == original and len(requests) == 3 and len(received) == 1
        assert client.get(endpoint).raise_for_status().json() == []

        confirmation = {'preview_token': preview['preview_token']}
        accepted = client.post(endpoint + '/confirm', json=confirmation).raise_for_status().json()
        tasks = _settled(client, trace, 9)
        replayed = [task for task in tasks if task['delivery_id'] in accepted['delivery_ids']]
        assert len(replayed) == 5 and len({task['notification_id'] for task in replayed}) == 3
        assert [task for task in tasks if task not in replayed] == original
        assert [body['group_id'] for _, path, _, body in requests if path == '/send/group'] == [
            'group-original', 'group-new']
        assert len(requests) == 6
        assert [str(msg['To']) for _, _, msg in received] == [
            'alice@example.test', 'alice@example.test', 'bob-fixed@example.test']
        assert client.post(endpoint + '/confirm', json=confirmation).status_code == 409
        [replay] = client.get(endpoint).raise_for_status().json()
        assert replay['delivery_ids'] == accepted['delivery_ids']
        assert any(row['action'] == 'events.replay' and row['success']
                   for row in client.get(f'{_ADMIN}/audit').raise_for_status().json())
