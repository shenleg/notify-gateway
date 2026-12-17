"""经真实 HTTP、持久存储与受控接收端验证事件重放。"""

import os
import time
from concurrent.futures import ThreadPoolExecutor

from playwright.sync_api import expect, sync_playwright

from test_channels import CHANNELS, _create, _receiver
from test_delivery import _bind, _DELIVERIES, _MAIN, _wait_task
from test_retry import _age_retention_fixtures
from test_rules import _rule, _RULES
from test_sources import _ACCOUNT, _login, _push, _records


def test_confirmed_replay_creates_new_tasks_once(serve, tmp_path):
    """未匹配事件采用当前规则，确认前不发送；并发确认和重启后重试不重复入队。"""
    with _receiver() as (url, received):
        with serve() as client:
            assert client.post('/api/admin/events/unknown/replay/preview').status_code == 401
            _login(client, tmp_path)
            binding = _bind(client, url)
            trace = _push(client, binding['source_id'], payload=_MAIN).raise_for_status().json()['trace_id']
            [original] = _records(client)
            assert original['status'] == 'unmatched'
            endpoint = f'/api/admin/events/{trace}/replay'
            client.put(_RULES, json=[_rule(binding)]).raise_for_status()

            preview = client.post(endpoint + '/preview').raise_for_status().json()
            [planned] = preview['tasks']
            assert planned['address'] == url
            assert planned['message'] == 'alice 向 lab/game 的 main 分支推送了代码\n修复启动'
            assert not planned['potential_duplicate']
            assert not received and client.get(_DELIVERIES).json() == []
            assert _records(client) == [original]

            confirmation = {'preview_token': preview['preview_token']}
            with ThreadPoolExecutor(max_workers=2) as pool:
                requests = [pool.submit(client.post, endpoint + '/confirm', json=confirmation) for _ in range(2)]
                responses = [request.result() for request in requests]
            assert sorted(response.status_code for response in responses) == [202, 409]
            [accepted] = [response.json() for response in responses if response.is_success]
            task = _wait_task(client, trace, 'success')
            assert accepted['delivery_ids'] == [task['delivery_id']]
            assert accepted['trace_id'] == trace and task['message'] == planned['message']
            assert len(received) == 1 and received[0][2]['message'] == planned['message']
            assert _records(client) == [original]
            [run] = client.get(endpoint).raise_for_status().json()
            assert run['delivery_ids'] == [task['delivery_id']]
            assert run['actor'] == _ACCOUNT['username']
            [audit] = [entry for entry in client.get('/api/admin/audit').json() if entry['action'] == 'events.replay']
            assert audit['success']
            repeated = client.post(endpoint + '/preview').raise_for_status().json()
            assert repeated['tasks'][0]['potential_duplicate']
            assert _wait_task(client, trace, 'success') == task

        with serve() as client:
            client.post('/api/login', json=_ACCOUNT).raise_for_status()
            assert client.post(endpoint + '/confirm', json=confirmation).status_code == 409
            assert client.get(endpoint).raise_for_status().json() == [run]
            assert _wait_task(client, trace, 'success') == task and len(received) == 1


def test_replay_requires_new_preview_after_policy_changes(serve, tmp_path):
    """目标变化时旧预览不能发到旧地址或未经确认的新地址。"""
    with _receiver() as (old_url, old_received), _receiver() as (new_url, new_received), serve() as client:
        _login(client, tmp_path)
        binding = _bind(client, old_url)
        trace = _push(client, binding['source_id'], payload=_MAIN).raise_for_status().json()['trace_id']
        original = _records(client)
        endpoint = f'/api/admin/events/{trace}/replay'
        client.put(_RULES, json=[_rule(binding)]).raise_for_status()
        old = client.post(endpoint + '/preview').raise_for_status().json()
        new_channel = _create(client, new_url, name='修复后的目标')
        client.put(_RULES, json=[_rule(binding, channel_ids=[new_channel])]).raise_for_status()
        stale = client.post(endpoint + '/confirm', json={'preview_token': old['preview_token']})
        assert stale.status_code == 409 and '重新预览' in stale.json()['detail']
        assert not old_received and not new_received
        assert client.get(_DELIVERIES).json() == [] and client.get(endpoint).json() == []
        new = client.post(endpoint + '/preview').raise_for_status().json()
        assert new['tasks'][0]['address'] == new_url
        client.post(endpoint + '/confirm', json={'preview_token': new['preview_token']}).raise_for_status()
        assert _wait_task(client, trace, 'success')['address'] == new_url
        assert not old_received and len(new_received) == 1
        assert _records(client) == original


def test_replay_in_browser(serve, tmp_path):
    """管理员在原事件下查看重复风险，可取消或确认；原任务和重放任务均可追溯。"""
    with _receiver() as (url, received), serve() as client, sync_playwright() as playwright:
        _login(client, tmp_path)
        binding = _bind(client, url)
        client.put(_RULES, json=[_rule(binding)]).raise_for_status()
        trace = _push(client, binding['source_id'], payload=_MAIN).raise_for_status().json()['trace_id']
        original = _wait_task(client, trace, 'success')
        browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
        page = browser.new_page(viewport={'width': 390, 'height': 844})
        page.goto(str(client.base_url))
        page.get_by_label('管理员账号').fill(_ACCOUNT['username'])
        page.get_by_label('密码', exact=True).fill(_ACCOUNT['password'])
        page.get_by_role('button', name='登录', exact=True).click()
        page.get_by_role('link', name='事件记录').click()
        page.get_by_role('button', name='查看详情：').click()
        start = page.get_by_role('button', name='预览重放')
        start.click(timeout=3000)
        panel = page.get_by_role('region', name='重放预览')
        expect(panel.get_by_text(url, exact=True)).to_be_visible()
        expect(panel.get_by_text('可能重复', exact=False)).to_be_visible()
        expect(panel.get_by_text('修复启动', exact=False)).to_be_visible()
        with page.expect_response(lambda response: '/api/admin/events?' in response.url):
            page.get_by_role('button', name='刷新事件').click()
        expect(panel.get_by_text(url, exact=True)).to_be_visible()
        panel.get_by_role('button', name='取消预览').click()
        expect(panel).to_have_count(0)
        assert len(received) == 1 and _wait_task(client, trace, 'success') == original
        start.click()
        panel.get_by_role('button', name='确认重放').click()
        expect(page.get_by_text('已创建 1 个新投递任务')).to_be_visible()
        expect(page.get_by_role('region', name='重放记录')).to_be_visible()
        expect(page.get_by_text(original['delivery_id'], exact=True)).to_be_visible()
        with page.expect_response(lambda response: '/api/admin/deliveries?' in response.url):
            page.get_by_role('button', name='刷新事件').click()
        tasks = client.get(_DELIVERIES, params={'trace_id': trace}).raise_for_status().json()
        assert len(tasks) == 2 and tasks[0] == original
        expect(page.get_by_text(tasks[1]['delivery_id'], exact=True).first).to_be_visible()
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        browser.close()


def test_replay_respects_notification_controls(serve, tmp_path):
    """关闭使已预览重放失效；暂停允许持久入队，并在恢复后发送。"""
    with _receiver() as (url, received), serve() as client:
        _login(client, tmp_path)
        binding = _bind(client, url)
        trace = _push(client, binding['source_id'], payload=_MAIN).raise_for_status().json()['trace_id']
        original = _records(client)
        endpoint = f'/api/admin/events/{trace}/replay'
        control = '/api/admin/notification-controls'
        scope = {'scope': 'rule', 'key': 'team'}
        client.put(_RULES, json=[_rule(binding)]).raise_for_status()
        open_plan = client.post(endpoint + '/preview').raise_for_status().json()
        close = client.post(control + '/preview', json=scope).raise_for_status().json()
        client.put(control, json=scope | {'mode': 'closed', 'confirmation': close['confirmation']}).raise_for_status()
        assert client.post(endpoint + '/confirm', json={'preview_token': open_plan['preview_token']}).status_code == 409
        closed = client.post(endpoint + '/preview').raise_for_status().json()
        assert closed['tasks'] == [] and '已关闭通知' in closed['reason']
        assert not received and client.get(_DELIVERIES).json() == []
        client.put(control, json=scope | {'mode': 'paused'}).raise_for_status()
        paused = client.post(endpoint + '/preview').raise_for_status().json()
        client.post(endpoint + '/confirm', json={'preview_token': paused['preview_token']}).raise_for_status()
        assert _wait_task(client, trace, 'pending') and not received
        client.put(control, json=scope | {'mode': 'open'}).raise_for_status()
        assert _wait_task(client, trace, 'success') and len(received) == 1
        assert _records(client) == original


def test_replay_webhook_body_is_confirmed_and_frozen(serve, tmp_path):
    """正文配置变化使预览失效；确认后暂停积压沿用原正文，发送时使用现行凭据。"""
    with _receiver(raw=True) as (url, received), serve() as client:
        _login(client, tmp_path)
        binding = _bind(client, url)
        trace = _push(client, binding['source_id'], payload=_MAIN).raise_for_status().json()['trace_id']
        [original] = _records(client)
        route = f'/api/admin/events/{trace}/replay'
        channel = f'{CHANNELS}/{binding["channel_id"]}'
        form = {'type': 'webhook', 'name': '研发', 'url': url, 'enabled': True, 'auth': 'bearer'}
        client.put(_RULES, json=[_rule(binding)]).raise_for_status()
        stale = client.post(route + '/preview').raise_for_status().json()
        client.put(channel, json=form | {'protocol': {
            'body_format': 'text', 'body_template': '{{ repository }} / {{ delivery_id }}',
        }}).raise_for_status()
        assert client.post(route + '/confirm', json={'preview_token': stale['preview_token']}).status_code == 409
        assert not received and client.get(_DELIVERIES).json() == []

        control = '/api/admin/notification-controls'
        scope = {'scope': 'rule', 'key': 'team'}
        client.put(control, json=scope | {'mode': 'paused'}).raise_for_status()
        current = client.post(route + '/preview').raise_for_status().json()
        [delivery_id] = client.post(route + '/confirm', json={
            'preview_token': current['preview_token'],
        }).raise_for_status().json()['delivery_ids']
        assert _wait_task(client, trace, 'pending')['delivery_id'] == delivery_id and not received
        client.put(channel, json=form | {'token': 'example-rotated', 'protocol': {'body_format': 'form'}}).raise_for_status()
        client.put(control, json=scope | {'mode': 'open'}).raise_for_status()
        assert _wait_task(client, trace, 'success')['delivery_id'] == delivery_id
        [(_, _, headers, body)] = received
        assert headers['Content-Type'] == 'text/plain; charset=utf-8'
        assert headers['Authorization'] == 'Bearer example-rotated'
        assert body == f'lab/game / {delivery_id}'.encode()
        assert _records(client) == [original]


def test_history_outputs_use_current_sensitive_fields(serve, tmp_path):
    """更新敏感字段后，历史模板和重放使用脱敏正文，但原任务仍保留快照。"""
    with _receiver() as (url, received), serve() as client:
        _login(client, tmp_path)
        binding = _bind(client, url)
        draft = {'body': '分支 {{ branch }}，内容 {{ data.head_commit.message }}'}
        template = client.post('/api/admin/templates', json=draft | {'name': '检查'}).raise_for_status().json()
        client.put(_RULES, json=[_rule(binding) | {'template_id': template['id']}]).raise_for_status()
        marker = 'new-sensitive-fixture'
        payload = _MAIN | {'head_commit': _MAIN['head_commit'] | {'message': marker}}
        trace = _push(client, binding['source_id'], payload=payload).raise_for_status().json()['trace_id']
        original = _wait_task(client, trace, 'success')
        assert original['message'] == f'分支 main，内容 {marker}'
        route = f'/api/admin/events/{trace}/replay'
        stale = client.post(route + '/preview').raise_for_status().json()['preview_token']
        client.put('/api/admin/logs/settings', json={'sensitive_fields': ['message']}).raise_for_status()
        template_result = client.post('/api/admin/templates/preview', json={'draft': draft, 'trace_id': trace}).raise_for_status()
        assert template_result.json()['messages']['webhook']['body'] == '分支 main，内容 ***'
        assert marker not in template_result.text
        assert client.post(route + '/confirm', json={'preview_token': stale}).status_code == 409
        preview = client.post(route + '/preview').raise_for_status()
        assert marker not in preview.text and not preview.json()['tasks'][0]['potential_duplicate']
        client.post(route + '/confirm', json={'preview_token': preview.json()['preview_token']}).raise_for_status()
        deadline = time.monotonic() + 5
        while len(received) < 2 and time.monotonic() < deadline:
            time.sleep(0.05)
        assert [body['message'] for _, _, body in received] == [original['message'], '分支 main，内容 ***']
        client.put('/api/admin/logs/settings', json={'sensitive_fields': []}).raise_for_status()
        tasks = client.get(_DELIVERIES, params={'trace_id': trace}).raise_for_status().json()
        assert tasks[0] == original


def test_replay_history_expires_only_with_finished_event(serve, tmp_path):
    """已完结的过期事件连同重放记录清理；同龄暂停任务及期限内重放均保留。"""
    with _receiver() as (url, received), serve() as client:
        _login(client, tmp_path)
        binding = _bind(client, url)
        traces = [_push(client, binding['source_id'], payload=_MAIN | {'after': digit * 40})
                  .raise_for_status().json()['trace_id'] for digit in ('1', '2', '3')]
        assert len(_records(client)) == 3
        client.put(_RULES, json=[_rule(binding)]).raise_for_status()
        routes = [f'/api/admin/events/{trace}/replay' for trace in traces]
        control = '/api/admin/notification-controls'
        scope = {'scope': 'rule', 'key': 'team'}
        history = []
        for index, (trace, route) in enumerate(zip(traces, routes)):
            if index == 2:
                client.put(control, json=scope | {'mode': 'paused'}).raise_for_status()
            preview = client.post(route + '/preview').raise_for_status().json()
            client.post(route + '/confirm', json={'preview_token': preview['preview_token']}).raise_for_status()
            _wait_task(client, trace, 'pending' if index == 2 else 'success')
            history.append(client.get(route).raise_for_status().json())
            assert len(history[-1]) == 1
        _age_retention_fixtures(tmp_path, (traces[0], traces[2]))
        client.put('/api/admin/logs/retention', json={'retention_days': 1}).raise_for_status()
        deadline = time.monotonic() + 8  # 跨过后台留存检查周期。
        while time.monotonic() < deadline and client.get(routes[0]).raise_for_status().json():
            time.sleep(0.05)
        assert client.get(routes[0]).raise_for_status().json() == []
        assert [client.get(route).raise_for_status().json() for route in routes[1:]] == history[1:]
        assert {entry['trace_id'] for entry in _records(client)} == set(traces[1:])
        assert _wait_task(client, traces[2], 'pending') and len(received) == 2
        client.put(control, json=scope | {'mode': 'open'}).raise_for_status()
        assert _wait_task(client, traces[2], 'success') and len(received) == 3
