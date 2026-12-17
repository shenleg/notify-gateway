"""用真实网关、受控 HTTP 接收端与浏览器验证人工补发。"""

import os
import sqlite3
import time
from contextlib import closing
from threading import Event

from playwright.sync_api import expect, sync_playwright

from test_delivery import _DELIVERIES, _MAIN, _RULES, _save_push, _wait_task
from test_retry import _send
from test_channels import CHANNELS, _create as _channel, _receiver
from test_sources import _ACCOUNT, _PUSH, _create as _source, _login, _push
from test_rules import _rule

_RESEND = f'{_DELIVERIES}/resend'


def test_resend_exhausted_task_with_fresh_budget(serve, tmp_path):
    """耗尽后换规则与凭据，补发仍沿用原投递快照，重新获得完整重试预算。"""
    responses = iter([503, 503, 503, 202])
    with _receiver(lambda: next(responses)) as (url, received), _receiver() as (new, other), serve() as client:
        assert client.post(_RESEND, json={'delivery_ids': ['missing']}).status_code == 401
        rule, trace = _send(client, tmp_path, url, [1])
        failed = _wait_task(client, trace, 'failed')
        task_id = failed['delivery_id']
        client.put(f"{CHANNELS}/{rule['channel_id']}", json={
            'type': 'webhook', 'url': url, 'name': '研发', 'enabled': True,
            'auth': 'bearer', 'token': 'example-resend-rotated'}).raise_for_status()
        _save_push(client, rule | {'channel_id': _channel(client, new)}).raise_for_status()
        result = client.post(_RESEND, json={'delivery_ids': [task_id]}).raise_for_status().json()
        assert result == {'queued': [task_id], 'skipped': []}
        done = _wait_task(client, trace, 'success')
        assert done['attempts'][:2] == failed['attempts']
        assert [attempt['http_status'] for attempt in done['attempts']] == [503, 503, 503, 202]
        assert done['address'] == url and not other
        assert len(received) == 4
        assert all(body == {key: failed[key] for key in ('delivery_id', 'notification_id', 'message')}
                   for _, _, body in received)
        assert [headers['Authorization'] for _, headers, _ in received] == [
            'Bearer example-channel'] * 2 + ['Bearer example-resend-rotated'] * 2
        audit = client.get('/api/admin/audit').raise_for_status().json()[0]
        assert audit['action'] == 'delivery.resend' and audit['success']
        assert audit['details'] == {'scope': {'delivery_ids': [task_id]}, **result}



def test_resend_selected_batch_skips_ineligible_tasks(serve, tmp_path):
    """批量只排队选中的最终失败项，跳过成功、在途、待发送和不存在的任务。"""
    release = Event()
    release.set()
    code = 400
    with _receiver(lambda: code, release=release) as (url, received), serve() as client:
        rule, first_trace = _send(client, tmp_path, url, [60])

        def push(letter):
            """提交独立推送 letter 并返回追踪 ID；上报错误透传。"""
            return _push(client, rule['source_id'], payload=_MAIN | {'after': letter * 40}).raise_for_status().json()['trace_id']

        first = _wait_task(client, first_trace, 'permanent')
        second_trace, unselected_trace = push('2'), push('c')
        second = _wait_task(client, second_trace, 'permanent')
        unselected = _wait_task(client, unselected_trace, 'permanent')
        code = 202
        success = _wait_task(client, push('d'), 'success')
        code = 503
        retrying = _wait_task(client, push('e'), 'temporary')
        release.clear()
        code = None
        sending = _wait_task(client, push('f'), 'sending')
        pending = _wait_task(client, push('1'), 'pending')
        try:
            missing = '0' * 32
            first_id, second_id = first['delivery_id'], second['delivery_id']
            excluded = [success, retrying, sending, pending]
            result = client.post(_RESEND, json={'delivery_ids': [
                first_id, second_id, first_id, *(task['delivery_id'] for task in excluded), missing,
            ]}).raise_for_status().json()
            assert result == {'queued': [first_id, second_id], 'skipped': [
                {'delivery_id': task['delivery_id'], 'reason': reason}
                for task, reason in zip(excluded, ['success', 'retry_scheduled', 'sending', 'pending'])
            ] + [{'delivery_id': missing, 'reason': 'missing'}]}
            code = 202
        finally:
            release.set()
        for trace in [first_trace, second_trace]:
            assert [a['http_status'] for a in _wait_task(client, trace, 'success')['attempts']] == [400, 202]
        assert _wait_task(client, unselected_trace, 'permanent') == unselected
        assert _wait_task(client, success['trace_id'], 'success') == success
        assert _wait_task(client, retrying['trace_id'], 'temporary') == retrying
        assert [body['delivery_id'] for _, _, body in received].count(first_id) == 2



def test_resend_from_event_and_delivery_pages(serve, tmp_path):
    """浏览器可按事件、单条和跨事件批次补发；不为无任务事件生成通知或重发成功项。"""
    code = 400
    with _receiver(lambda: code) as (url, received), serve() as client, sync_playwright() as playwright:
        rule, trace = _send(client, tmp_path, url, [])
        original = _wait_task(client, trace, 'permanent')
        filtered = _push(client, rule['source_id'], payload=_PUSH).raise_for_status().json()['trace_id']
        browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
        page = browser.new_page(viewport={'width': 390, 'height': 844})
        page.goto(str(client.base_url))
        page.get_by_label('管理员账号').fill(_ACCOUNT['username'])
        page.get_by_label('密码', exact=True).fill(_ACCOUNT['password'])
        page.get_by_role('button', name='登录', exact=True).click()
        page.get_by_role('link', name='事件记录').click()
        summaries = page.get_by_role('button', name='查看详情：')
        expect(summaries).to_have_count(2)
        page.get_by_role('button', name=filtered).click()
        event = page.get_by_role('complementary', name='事件详情')
        expect(event.get_by_text('此事件未产生投递任务，无法补发。')).to_be_visible()
        assert client.post(_RESEND, json={'trace_id': filtered}).raise_for_status().json() == {
            'queued': [], 'skipped': []}
        page.get_by_role('button', name=trace).click()
        code = 202
        event.get_by_role('button', name='补发此事件失败项').click()
        expect(event.get_by_role('status').filter(has_text='已安排 1 项补发')).to_be_visible()
        done = _wait_task(client, trace, 'success')
        assert done['attempts'][0] == original['attempts'][0]
        assert received[0][2] == received[1][2]
        page.get_by_role('button', name='刷新事件').click()
        expect(event.get_by_role('button', name='补发此事件失败项')).to_be_disabled()
        expect(event.get_by_text('已成功，不可补发')).to_be_visible()

        code = 400
        failed = []
        for letter in ('2', '3', '4'):
            other = _push(client, rule['source_id'], payload=_MAIN | {'after': letter * 40})
            failed.append(_wait_task(client, other.raise_for_status().json()['trace_id'], 'permanent'))
        page.get_by_role('link', name='投递记录').click()
        code = 202
        for task in failed[:2]:
            page.get_by_role('checkbox', name=f"选择投递任务 {task['delivery_id']}").check()
        page.get_by_role('button', name='补发选中项').click()
        expect(page.get_by_role('status').filter(has_text='已安排 2 项补发')).to_be_visible()
        page.get_by_role('button', name=failed[-1]['delivery_id']).click()
        last = page.get_by_role('complementary', name='投递详情')
        last.get_by_role('button', name='补发此任务').click()
        expect(page.get_by_role('status').filter(has_text='已安排 1 项补发')).to_be_visible()
        for task in failed:
            assert len(_wait_task(client, task['trace_id'], 'success')['attempts']) == 2
        assert len(received) == 8
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        page.get_by_role('link', name='网关管理').click()
        expect(page.get_by_text('补发投递任务', exact=True)).to_have_count(4)
        page.get_by_text('已排队 1 项，跳过 0 项', exact=True).first.click()
        expect(page.get_by_text(f"已排队：{failed[-1]['delivery_id']}", exact=True)).to_be_visible()
        browser.close()



def test_resend_does_not_reopen_cancelled_task(serve, tmp_path):
    """已取消的历史任务不能通过选中补发或事件补发重新进入队列。"""
    with _receiver(400) as (url, received):
        with serve() as client:
            _, trace = _send(client, tmp_path, url, [])
            failed = _wait_task(client, trace, 'permanent')
        task_id = failed['delivery_id']
        # 关闭通知的公开入口尚未集成；只用持久化夹具模拟取消，仍通过 HTTP 核对补发行为。
        with closing(sqlite3.connect(tmp_path / 'data/gateway.sqlite3')) as db, db:
            db.execute("UPDATE deliveries SET status='cancelled' WHERE delivery_id=?", (task_id,))
        with serve() as client:
            client.post('/api/login', json=_ACCOUNT).raise_for_status()
            cancelled = _wait_task(client, trace, 'cancelled')
            assert cancelled['resend_blocked_reason'] == 'cancelled'
            for scope in [{'delivery_ids': [task_id]}, {'trace_id': trace}]:
                assert client.post(_RESEND, json=scope).raise_for_status().json() == {
                    'queued': [], 'skipped': [{'delivery_id': task_id, 'reason': 'cancelled'}]}
            assert _wait_task(client, trace, 'cancelled') == cancelled
        assert len(received) == 1



def test_event_resend_queues_every_failure_without_resending_success(serve, tmp_path):
    """同一事件的两个失败目标一起补发，已成功的第三个目标只收到首次请求。"""
    code = 400
    with (_receiver(lambda: code) as (dev, rejected_dev), _receiver(lambda: code) as (ops, rejected_ops),
          _receiver() as (ok, received), serve() as client):
        _login(client, tmp_path)
        binding = {'source_id': _source(client)}
        ids = [_channel(client, url) for url in (dev, ops, ok)]
        client.put(_RULES, json=[_rule(binding | {'channel_id': ids[0]}, channel_ids=ids)]).raise_for_status()
        trace = _push(client, binding['source_id'], payload=_MAIN).raise_for_status().json()['trace_id']
        deadline = time.monotonic() + 4  # 等待该事件的三个目标都结算。
        while time.monotonic() < deadline:
            tasks = client.get(_DELIVERIES, params={'trace_id': trace}).raise_for_status().json()
            if len(tasks) == 3 and [task['status'] for task in tasks] == ['permanent', 'permanent', 'success']:
                break
            time.sleep(0.03)
        else:
            raise AssertionError(f'未等到两个失败项和一个成功项：{tasks}')
        code = 202
        assert client.post(_RESEND, json={'trace_id': trace}).raise_for_status().json() == {
            'queued': [task['delivery_id'] for task in tasks[:2]],
            'skipped': [{'delivery_id': tasks[2]['delivery_id'], 'reason': 'success'}],
        }
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            done = client.get(_DELIVERIES, params={'trace_id': trace}).raise_for_status().json()
            if all(task['status'] == 'success' for task in done):
                break
            time.sleep(0.03)
        assert done[2] == tasks[2] and len(received) == 1
        for original, task, requests in zip(tasks[:2], done[:2], (rejected_dev, rejected_ops)):
            assert task['attempts'][0] == original['attempts'][0]
            assert [attempt['http_status'] for attempt in task['attempts']] == [400, 202]
            assert len(requests) == 2 and requests[0][2] == requests[1][2]
