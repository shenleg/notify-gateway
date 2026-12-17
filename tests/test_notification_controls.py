"""从管理接口、真实事件和本地接收端验证关闭与暂停的处置。"""

import os
import time
from threading import Event

import pytest
from playwright.sync_api import expect, sync_playwright

from test_backup import _run

from test_channels import _create as _channel, _receiver
from test_delivery import _DELIVERIES, _MAIN, _bind
from test_rules import _RULES, _rule
from test_sources import _ACCOUNT, _login, _push, _records

_CONTROL = '/api/admin/notification-controls'


def _emit(client, binding, suffix):
    """用绑定和不同提交标识接收一个事件，返回追踪 ID；HTTP 错误透传。"""
    return _push(client, binding['source_id'], payload=_MAIN | {'after': suffix * 40}).raise_for_status().json()['trace_id']


def _states(client, trace, expected):
    """等待指定追踪的渠道状态达到 expected，返回任务；网络或等待失败透传。"""
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        tasks = client.get(_DELIVERIES, params={'trace_id': trace}).raise_for_status().json()
        if {t['channel_id']: t['status'] for t in tasks} == expected:
            return tasks
        time.sleep(0.03)
    raise AssertionError(tasks)


def test_channel_close_requires_current_preview_and_does_not_backfill(serve, tmp_path):
    """同一事件另一渠道照常发送；过期确认不改变策略，关闭取消两项，重开不追发。"""
    with _receiver() as (url, held), _receiver() as (other_url, outside), serve() as client:
        assert client.get(_CONTROL).status_code == 401
        _login(client, tmp_path)
        binding = _bind(client, url)
        channel, other = binding['channel_id'], _channel(client, other_url)
        client.put(_RULES, json=[_rule(binding, channel_ids=[channel, other])]).raise_for_status()
        scope = {'scope': 'channel', 'key': channel}
        client.put(_CONTROL, json=scope | {'mode': 'paused'}).raise_for_status()
        first = _emit(client, binding, 'c')
        _states(client, first, {channel: 'pending', other: 'success'})
        preview = client.post(_CONTROL + '/preview', json=scope).raise_for_status().json()
        assert preview['cancel_count'] == 1
        second = _emit(client, binding, 'd')
        _states(client, second, {channel: 'pending', other: 'success'})
        close = scope | {'mode': 'closed'}
        assert client.put(_CONTROL, json=close).status_code == 422
        assert client.put(_CONTROL, json=close | {'confirmation': preview['confirmation']}).status_code == 409
        assert client.get(_CONTROL).raise_for_status().json() == [scope | {'mode': 'paused'}]
        preview = client.post(_CONTROL + '/preview', json=scope).raise_for_status().json()
        assert preview['cancel_count'] == 2
        assert client.put(_CONTROL, json=close | {'confirmation': preview['confirmation']}).raise_for_status().json()['cancelled'] == 2
        for trace in (first, second):
            tasks = _states(client, trace, {channel: 'cancelled', other: 'success'})
            cancelled = next(t for t in tasks if t['channel_id'] == channel)
            assert not cancelled['attempts']
            timeline = client.get(f'/api/admin/events/{trace}/timeline').raise_for_status().json()
            recorded = next(t for t in timeline['deliveries'] if t['delivery_id'] == cancelled['delivery_id'])
            assert recorded['status'] == 'cancelled' and recorded['control_mode'] == 'closed'
            assert recorded['cancellation_reason'] and recorded['attempts'] == []
        audit = client.get('/api/admin/audit').json()[0]
        assert audit['action'] == 'notification_control.close'
        assert audit['details'] == scope | {'cancelled': 2}
        during = _emit(client, binding, 'e')
        _states(client, during, {other: 'success'})
        assert '关闭' in next(r for r in _records(client) if r['trace_id'] == during)['reason']
        client.put(_CONTROL, json=scope | {'mode': 'open'}).raise_for_status()
        after = _emit(client, binding, 'f')
        _states(client, after, {channel: 'success', other: 'success'})
        assert len(held) == 1 and len(outside) == 4


@pytest.mark.parametrize('kind', ['global', 'source', 'event_type', 'rule'])
def test_pause_persists_until_all_matching_scopes_resume(serve, tmp_path, kind):
    """暂停保留旧任务和重启期间新任务；只解除一层不能绕过另一层。"""
    with _receiver() as (url, inside), _receiver() as (other_url, outside):
        with serve() as client:
            _login(client, tmp_path)
            binding = _bind(client, url)
            channel, other = binding['channel_id'], _channel(client, other_url)
            client.put(_RULES, json=[_rule(binding), _rule(binding, id='other', channel_ids=[other])]).raise_for_status()
            key = {'global': '', 'source': binding['source_id'], 'event_type': 'gitea.push', 'rule': 'team'}[kind]
            scope = {'scope': kind, 'key': key}
            overlapping = {'scope': 'channel', 'key': channel}
            client.put(_CONTROL, json=scope | {'mode': 'paused'}).raise_for_status()
            first = _emit(client, binding, '6')
            expected = {channel: 'pending', other: 'success' if kind == 'rule' else 'pending'}
            _states(client, first, expected)
        with serve() as client:
            client.post('/api/login', json=_ACCOUNT).raise_for_status()
            assert client.get(_CONTROL).json() == [scope | {'mode': 'paused'}]
            client.put(_CONTROL, json=overlapping | {'mode': 'paused'}).raise_for_status()
            second = _emit(client, binding, '7')
            for trace in (first, second):
                tasks = _states(client, trace, expected)
                held = next(t for t in tasks if t['channel_id'] == channel)
                assert held['control_mode'] == 'paused' and not held['attempts']
            client.put(_CONTROL, json=scope | {'mode': 'open'}).raise_for_status()
            for trace in (first, second):
                _states(client, trace, {channel: 'pending', other: 'success'})
            assert not inside and len(outside) == 2
            client.put(_CONTROL, json=overlapping | {'mode': 'open'}).raise_for_status()
            for trace in (first, second):
                _states(client, trace, {channel: 'success', other: 'success'})
            assert len(inside) == 2 and len(outside) == 2


def test_recovery_confirmation_obeys_controls(serve, tmp_path):
    """恢复保留关闭与暂停：关闭拒绝确认，暂停只入队，解除后才发送。"""
    home, snapshot, restored = (tmp_path / name for name in ('live', 'snapshot', 'restored'))
    with _receiver() as (url, received):
        with serve(home=home) as client:
            _login(client, home)
            binding = _bind(client, url)
            channel = binding['channel_id']
            client.put(_RULES, json=[_rule(binding)]).raise_for_status()
            scope = {'scope': 'channel', 'key': channel}
            client.put(_CONTROL, json=scope | {'mode': 'paused'}).raise_for_status()
            trace = _emit(client, binding, '8')
            [task] = _states(client, trace, {channel: 'pending'})
            _run('backup', home, snapshot)
        _run('restore', snapshot, restored)
        with serve(home=restored) as client:
            client.post('/api/login', json=_ACCOUNT).raise_for_status()
            assert client.get(_CONTROL).json() == [scope | {'mode': 'paused'}]
            endpoint = f"{_DELIVERIES}/{task['delivery_id']}/recovery-retry"
            preview = client.post(_CONTROL + '/preview', json=scope).raise_for_status().json()
            assert preview['cancel_count'] == 0  # 尚未确认的恢复项不是可发送积压。
            client.put(_CONTROL, json=scope | {'mode': 'closed', 'confirmation': preview['confirmation']}).raise_for_status()
            assert client.post(endpoint, json={'confirm': True}).status_code == 409
            _states(client, trace, {channel: 'recovery_hold'})
            client.put(_CONTROL, json=scope | {'mode': 'paused'}).raise_for_status()
            client.post(endpoint, json={'confirm': True}).raise_for_status()
            _states(client, trace, {channel: 'pending'})
            assert not received
            client.put(_CONTROL, json=scope | {'mode': 'open'}).raise_for_status()
            _states(client, trace, {channel: 'success'})
            assert len(received) == 1 and received[0][2]['delivery_id'] == task['delivery_id']


def test_notification_controls_browser(serve, tmp_path):
    """后台先显示待取消数，确认后呈现实际结果，事件页面可追溯取消原因。"""
    with _receiver() as (url, received), serve() as client:
        _login(client, tmp_path)
        binding = _bind(client, url)
        channel = binding['channel_id']
        client.put(_RULES, json=[_rule(binding)]).raise_for_status()
        client.put(_CONTROL, json={'scope': 'global', 'mode': 'paused'}).raise_for_status()
        trace = _emit(client, binding, '9')
        _states(client, trace, {channel: 'pending'})
        with sync_playwright() as browser:
            chromium = browser.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
            context = chromium.new_context()
            context.add_cookies([{'name': 'session', 'value': client.cookies['session'], 'url': str(client.base_url)}])
            page = context.new_page()
            page.goto(str(client.base_url))
            trigger = page.get_by_role('button', name='关闭通知', exact=True)
            dialog = page.get_by_role('alertdialog', name='确认关闭通知')
            trigger.click()
            expect(dialog.get_by_text('将取消 1 个待发送任务。', exact=False)).to_be_visible()
            dialog.get_by_role('button', name='返回').click()
            expect(trigger).to_be_focused()
            _states(client, trace, {channel: 'pending'})
            trigger.click()
            dialog.get_by_role('button', name='确认关闭').click()
            expect(page.get_by_text('已关闭通知，取消 1 个任务。', exact=True)).to_be_visible()
            _states(client, trace, {channel: 'cancelled'})
            expect(page.get_by_text('关闭通知 · 全局 · 取消 1 个任务')).to_be_visible()
            page.get_by_role('link', name='事件记录').click()
            page.get_by_role('button', name='查看详情：').click()
            expect(page.get_by_text('投递任务 · 已取消')).to_be_visible()
            expect(page.get_by_text('全局已关闭通知', exact=True)).to_be_visible()
            assert not received


def test_resend_obeys_close_and_pause(serve, tmp_path):
    """已失败原任务在关闭时拒绝补发；暂停只排队，恢复后仍用原投递标识。"""
    code = 400
    with _receiver(lambda: code) as (url, received), serve() as client:
        _login(client, tmp_path)
        binding = _bind(client, url)
        channel = binding['channel_id']
        client.put(_RULES, json=[_rule(binding)]).raise_for_status()
        trace = _emit(client, binding, 'a')
        [failed] = _states(client, trace, {channel: 'permanent'})
        scope = {'scope': 'rule', 'key': 'team'}
        preview = client.post(_CONTROL + '/preview', json=scope).raise_for_status().json()
        assert preview['cancel_count'] == 0
        client.put(_CONTROL, json=scope | {'mode': 'closed', 'confirmation': preview['confirmation']}).raise_for_status()
        code = 202
        resend = _DELIVERIES + '/resend'
        task_id = failed['delivery_id']
        assert client.post(resend, json={'trace_id': trace}).raise_for_status().json() == {
            'queued': [], 'skipped': [{'delivery_id': task_id, 'reason': 'notification_closed'}]}
        [blocked] = _states(client, trace, {channel: 'permanent'})
        assert blocked['resend_blocked_reason'] == 'notification_closed'
        client.put(_CONTROL, json=scope | {'mode': 'paused'}).raise_for_status()
        assert client.post(resend, json={'delivery_ids': [task_id]}).raise_for_status().json()['queued'] == [task_id]
        [paused] = _states(client, trace, {channel: 'pending'})
        assert paused['attempts'] == failed['attempts'] and len(received) == 1
        client.put(_CONTROL, json=scope | {'mode': 'open'}).raise_for_status()
        [done] = _states(client, trace, {channel: 'success'})
        assert done['delivery_id'] == task_id and len(received) == 2


def test_close_cancels_retry_but_does_not_retract_inflight_request(serve, tmp_path):
    """预览只统计等待中的重试；在途请求收到真实结果，重开不自动补发两者。"""
    release = Event()
    release.set()
    with _receiver(503, release=release) as (url, received), serve() as client:
        _login(client, tmp_path)
        binding = _bind(client, url)
        channel = binding['channel_id']
        client.put(_RULES, json=[_rule(binding)]).raise_for_status()
        client.put('/api/admin/retry-policy', json={'intervals_seconds': [60]}).raise_for_status()
        trace = _emit(client, binding, 'b')
        [waiting] = _states(client, trace, {channel: 'temporary'})
        assert waiting['next_retry_at']
        release.clear()
        try:
            active = _emit(client, binding, 'c')
            _states(client, active, {channel: 'sending'})
            deadline = time.monotonic() + 2
            while len(received) < 2 and time.monotonic() < deadline:
                time.sleep(0.01)
            assert len(received) == 2
            scope = {'scope': 'event_type', 'key': 'gitea.push'}
            preview = client.post(_CONTROL + '/preview', json=scope).raise_for_status().json()
            assert preview['cancel_count'] == 1
            client.put(_CONTROL, json=scope | {'mode': 'closed', 'confirmation': preview['confirmation']}).raise_for_status()
            [cancelled] = _states(client, trace, {channel: 'cancelled'})
            assert cancelled['next_retry_at'] is None and cancelled['attempts'] == waiting['attempts']
            _states(client, active, {channel: 'sending'})
            client.put(_CONTROL, json=scope | {'mode': 'open'}).raise_for_status()
        finally:
            release.set()
        [settled] = _states(client, active, {channel: 'temporary'})
        assert settled['next_retry_at'] is None and settled['attempts'][0]['http_status'] == 503
        assert len(received) == 2
