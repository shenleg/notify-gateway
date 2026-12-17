"""经真实管理接口、可变响应接收端和进程重启验证自动重试的边界。"""

import os
import socket
import sqlite3
import time
from contextlib import closing
from datetime import UTC, datetime, timedelta
from threading import Event

import yaml
from playwright.sync_api import expect, sync_playwright

from test_channels import CHANNELS, _create as _channel, _receiver
from test_delivery import _MAIN, _bind, _save_push, _wait_task
from test_sources import _ACCOUNT, _login, _push

_POLICY = '/api/admin/retry-policy'


def test_retry_policy(serve, tmp_path):
    """旧配置自动使用五次退避；表单与 YAML 共享校验，空列表显式关闭自动重试。"""
    with serve() as client:
        assert client.get(_POLICY).status_code == 401
        _login(client, tmp_path)
        assert client.get(_POLICY).raise_for_status().json() == {'intervals_seconds': [10, 30, 60, 300, 900]}
        path = tmp_path / 'config/gateway.yaml'
        for intervals in [[1, 2], []]:
            policy = {'intervals_seconds': intervals}
            assert client.put(_POLICY, json=policy).raise_for_status().json() == policy
            assert yaml.safe_load(path.read_text())['retry_policy'] == policy
            audit = client.get('/api/admin/audit').json()[0]
            assert audit['action'] == 'retry.update' and audit['success']
        saved = yaml.safe_load(path.read_text())
        for invalid in [[0], [-1], [True], [1.5], ['5'], [10**15]]:
            bad = {'intervals_seconds': invalid}
            assert client.put(_POLICY, json=bad).status_code == 422
            path.write_text(yaml.safe_dump(saved | {'retry_policy': bad}))
            assert 'retry_policy' in client.get('/api/admin/config').json()['error']
            assert client.get(_POLICY).json() == policy
        updated = {'intervals_seconds': [2, 4, 8]}
        path.write_text(yaml.safe_dump(saved | {'retry_policy': updated}))
        assert client.get(_POLICY).json() == updated


def _send(client, home, url, intervals):
    """用管理会话和宿主目录配置间隔及接收地址，返回规则与首次推送追踪 ID；HTTP 错误透传。"""
    _login(client, home)
    client.put(_POLICY, json={'intervals_seconds': intervals}).raise_for_status()
    rule = _bind(client, url)
    _save_push(client, rule).raise_for_status()
    trace = _push(client, rule['source_id'], payload=_MAIN).raise_for_status().json()['trace_id']
    return rule, trace


def test_retry_original_task_with_rotated_token(serve, tmp_path):
    """接收端先返回 503，等待时改投另一实例；旧任务仍发原文到原址并使用同址新凭据。"""
    code = 503
    with _receiver(lambda: code) as (url, received), _receiver() as (new, other), serve() as client:
        rule, trace = _send(client, tmp_path, url, [2])
        waiting = _wait_task(client, trace, 'temporary')
        due = datetime.fromisoformat(waiting['next_retry_at'])
        assert (due - datetime.fromisoformat(waiting['attempts'][0]['finished_at'])).total_seconds() == 2
        client.put(f"{CHANNELS}/{rule['channel_id']}", json={
            'type': 'webhook', 'url': url, 'name': '研发', 'enabled': True,
            'auth': 'bearer', 'token': 'fake-rotated'}).raise_for_status()
        _save_push(client, rule | {'channel_id': _channel(client, new)}).raise_for_status()
        code = 202
        # 另一成功任务应立即处理，不能阻塞在退避等待中，也不应一并重发。
        later = _push(client, rule['source_id'], payload=_MAIN | {'after': 'c' * 40}).json()['trace_id']
        success = _wait_task(client, later, 'success')
        assert datetime.fromisoformat(success['attempts'][0]['started_at']) < due
        done = _wait_task(client, trace, 'success')
        assert done['next_retry_at'] is None and done['address'] == url
        assert [a['http_status'] for a in done['attempts']] == [503, 202]
        assert datetime.fromisoformat(done['attempts'][1]['started_at']) >= due
        assert [headers['Authorization'] for _, headers, _ in received] == [
            'Bearer example-channel', 'Bearer fake-rotated']
        assert received[0][2] == received[1][2] == {k: done[k] for k in ('delivery_id', 'notification_id', 'message')}
        assert len(other) == 1 and _wait_task(client, later, 'success') == success
        assert 'fake-rotated' not in str(done) + (tmp_path / 'config/gateway.yaml').read_text()


def test_retry_does_not_forward_token_after_endpoint_change(serve, tmp_path):
    """同一渠道实例换地址后，原任务不改投，新地址令牌也不得发到原址。"""
    with _receiver(503) as (old, received), _receiver() as (new, redirected), serve() as client:
        rule, trace = _send(client, tmp_path, old, [2])
        waiting = _wait_task(client, trace, 'temporary')
        client.put(f"{CHANNELS}/{rule['channel_id']}", json={
            'type': 'webhook', 'url': new, 'name': '迁移后的研发', 'enabled': True,
            'auth': 'bearer', 'token': 'example-new-site'}).raise_for_status()
        stopped = _wait_task(client, trace, 'permanent')
        assert stopped['address'] == old and stopped['delivery_id'] == waiting['delivery_id']
        assert stopped['next_retry_at'] is None
        assert stopped['attempts'][0] == waiting['attempts'][0]
        assert '未授权此投递地址' in stopped['attempts'][1]['detail']
        assert len(received) == 1 and not redirected


def test_crash_in_flight_then_during_backoff(serve, tmp_path):
    """先强停已收未答的请求，再中断退避；重启不重算到期时间，也不改写未知结果。"""
    release = Event()
    responses = iter([None, 202])
    with _receiver(lambda: next(responses), release=release) as (url, received):
        with serve(crash=True) as client:
            _, trace = _send(client, tmp_path, url, [3])
            _wait_task(client, trace, 'sending')
            deadline = time.monotonic() + 2  # 先确认接收端确实收到报文，再强停网关。
            while not received and time.monotonic() < deadline:
                time.sleep(0.01)
            assert len(received) == 1
        release.set()
        with serve(crash=True) as client:
            client.post('/api/login', json=_ACCOUNT).raise_for_status()
            waiting = _wait_task(client, trace, 'unknown')
            assert waiting['next_retry_at'] and '中断' in waiting['attempts'][0]['detail']
        with serve() as client:
            client.post('/api/login', json=_ACCOUNT).raise_for_status()
            assert _wait_task(client, trace, 'unknown') == waiting
            done = _wait_task(client, trace, 'success')
            first, second = done['attempts']
            assert first == waiting['attempts'][0] and first['status'] == 'unknown'
            assert second['started_at'] >= waiting['next_retry_at'] and second['status'] == 'success'
            assert len(received) == 2 and received[0][2] == received[1][2]


def _age_retention_fixtures(home, traces):
    """将隔离目录 home 中指定 traces 和日志的写入时间倒推两天；无返回值，数据库错误透传。"""
    past = (datetime.now(UTC) - timedelta(days=2)).isoformat()
    with closing(sqlite3.connect(home / 'data/gateway.sqlite3')) as db, db:
        for trace in traces:
            db.execute('UPDATE events SET received_at=? WHERE trace_id=?', (past, trace))
            db.execute('''UPDATE deliveries SET created_at=? WHERE notification_id IN
                          (SELECT notification_id FROM notifications WHERE trace_id=?)''', (past, trace))
            db.execute('''UPDATE attempts SET started_at=?, finished_at=
                          CASE WHEN finished_at IS NOT NULL THEN ? END WHERE delivery_id IN
                          (SELECT d.delivery_id FROM deliveries d JOIN notifications n
                           ON d.notification_id=n.notification_id WHERE n.trace_id=?)''', (past, past, trace))
        db.execute('UPDATE audit SET time=?', (past,))
    with closing(sqlite3.connect(home / 'logs/runtime.sqlite3')) as db, db:
        db.execute('UPDATE system SET time=?', (past,))
        db.execute('UPDATE access SET time=?', (past,))


def test_hot_retention_keeps_unfinished_delivery_through_restart(serve, tmp_path):
    """热加载清理旧终态；跨期的中断投递仍能重启重试，保留原始尝试且不暴露凭据。"""
    release = Event()
    release.set()
    responses = iter([202, None, 202])
    with _receiver(lambda: next(responses), release=release) as (url, received):
        with serve(crash=True) as client:
            rule, old = _send(client, tmp_path, url, [12])
            _wait_task(client, old, 'success')
            release.clear()
            trace = _push(client, rule['source_id'], payload=_MAIN | {'after': 'f' * 40}).json()['trace_id']
            sending = _wait_task(client, trace, 'sending')
            deadline = time.monotonic() + 2
            while len(received) < 2 and time.monotonic() < deadline:
                time.sleep(0.01)
            assert len(received) == 2
        release.set()
        _age_retention_fixtures(tmp_path, (old, trace))
        with serve() as client:
            client.post('/api/login', json=_ACCOUNT).raise_for_status()
            waiting = _wait_task(client, trace, 'unknown')
            assert client.get('/api/admin/deliveries', params={'trace_id': old}).json()
            assert len(client.get('/api/admin/logs/system').json()) == 2
            assert any(item['action'] == 'setup' for item in client.get('/api/admin/audit').json())
            path = tmp_path / 'config/gateway.yaml'
            path.write_text(yaml.safe_dump(yaml.safe_load(path.read_text()) | {'retention_days': 1}))
            # 热加载由空闲维护线程主动检测，而非查询历史时才清理。
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                system = client.get('/api/admin/logs/system').raise_for_status().json()
                if any('历史清理' in item['message'] for item in system):
                    break
                time.sleep(0.05)
            else:
                raise AssertionError('热加载后未执行历史清理')
            assert [item['message'] for item in system if item['message'] == '网关启动'] == ['网关启动']
            assert not any(item['action'] == 'setup' for item in client.get('/api/admin/audit').json())
            assert client.get('/api/admin/deliveries', params={'trace_id': old}).json() == []
            events = client.get('/api/admin/events').raise_for_status().json()
            assert trace in {event['trace_id'] for event in events} and old not in {event['trace_id'] for event in events}
            assert _wait_task(client, trace, 'unknown') == waiting
            done = _wait_task(client, trace, 'success', timeout=15)
            assert done['delivery_id'] == sending['delivery_id']
            assert done['attempts'][0] == waiting['attempts'][0]
            assert received[1][2] == received[2][2]
            duplicate = _push(client, rule['source_id'], payload=_MAIN).raise_for_status().json()
            assert duplicate == {'trace_id': old, 'duplicate': True}
            assert client.get('/api/admin/deliveries', params={'trace_id': old}).json() == []
            assert 'example-channel' not in str(events) + str(done) + str(system) + path.read_text()
            with sync_playwright() as pw:
                browser = pw.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
                page = browser.new_page()
                page.goto(str(client.base_url) + '/#events')
                page.get_by_label('管理员账号').fill(_ACCOUNT['username'])
                page.get_by_label('密码', exact=True).fill(_ACCOUNT['password'])
                page.get_by_role('button', name='登录', exact=True).click()
                rows = page.get_by_role('button', name='查看详情：')
                expect(rows).to_have_count(1)
                rows.click()
                entry = page.get_by_role('complementary', name='事件详情')
                expect(entry.get_by_text(trace, exact=True)).to_be_visible()
                expect(entry.get_by_text(done['delivery_id'], exact=True)).to_be_visible()
                expect(entry.get_by_text('投递任务 · 发送成功')).to_be_visible()
                expect(entry.get_by_text('上次发送中断', exact=False)).to_be_visible()
                assert 'example-channel' not in page.locator('body').inner_text()
                browser.close()


def test_retention_expires_filtered_event_without_delivery(serve, tmp_path):
    """过滤是已结算的事件结果，到期后清理时间线但保留原去重回执。"""
    with _receiver() as (url, received), serve() as client:
        _login(client, tmp_path)
        binding = _bind(client, url)
        client.put('/api/admin/rules', json=[{
            'id': 'bot-only', 'enabled': True, 'source_id': binding['source_id'], 'event_type': 'gitea.push',
            'conditions': [{'field': 'actor', 'op': 'eq', 'value': 'bot'}],
            'channel_ids': [binding['channel_id']],
        }]).raise_for_status()
        source = binding['source_id']
        trace = _push(client, source, payload=_MAIN).raise_for_status().json()['trace_id']
        timeline = f'/api/admin/events/{trace}/timeline'
        assert client.get(timeline).raise_for_status().json()['event']['status'] == 'filtered'
        _age_retention_fixtures(tmp_path, (trace,))
        client.put('/api/admin/logs/retention', json={'retention_days': 1}).raise_for_status()
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if client.get(timeline).status_code == 404:
                break
            time.sleep(0.05)
        else:
            raise AssertionError('到期的过滤事件仍保留处理时间线')
        assert _push(client, source, payload=_MAIN).raise_for_status().json() == {'trace_id': trace, 'duplicate': True}
        assert not received


def test_retention_preserves_other_unfinished_states(serve, tmp_path):
    """独立造数验证旧暂停、恢复待确认、待发和仍在发送的投递，不影响期限内已完成任务。"""
    with _receiver() as (url, _), serve() as client:
        rule, original = _send(client, tmp_path, url, [])
        _wait_task(client, original, 'success')
        states = ('paused', 'recovery_hold', 'pending', 'sending')
        traces = {}
        for index, state in enumerate(states):
            trace = _push(client, rule['source_id'], payload=_MAIN | {'after': str(index) * 40}).json()['trace_id']
            _wait_task(client, trace, 'success')
            traces[state] = trace
        _age_retention_fixtures(tmp_path, traces.values())
        with closing(sqlite3.connect(tmp_path / 'data/gateway.sqlite3')) as db, db:
            for state, trace in traces.items():
                db.execute('''UPDATE deliveries SET status=? WHERE notification_id IN
                              (SELECT notification_id FROM notifications WHERE trace_id=?)''', (state, trace))
        client.put('/api/admin/logs/retention', json={'retention_days': 1}).raise_for_status()
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if any('历史清理' in row['message'] for row in client.get('/api/admin/logs/system').json()):
                break
            time.sleep(0.05)
        else:
            raise AssertionError('保存期限后未执行历史清理')
        visible = {event['trace_id'] for event in client.get('/api/admin/events').raise_for_status().json()}
        assert visible >= {original, *traces.values()}
        for trace in traces.values():
            [task] = client.get('/api/admin/deliveries', params={'trace_id': trace}).raise_for_status().json()
            assert task['attempts']
        _wait_task(client, original, 'success')


def test_permanent_rejection_does_not_retry(serve, tmp_path):
    """正式 Webhook 收到 HTTP 400 后即使接收端恢复，也不应进入重试。"""
    code = 400
    with _receiver(lambda: code) as (url, received), serve() as client:
        rule, trace = _send(client, tmp_path, url, [1])
        rejected = _wait_task(client, trace, 'permanent')
        assert rejected['next_retry_at'] is None
        assert [(a['status'], a['http_status']) for a in rejected['attempts']] == [('permanent', 400)]
        code = 503
        other = _push(client, rule['source_id'], payload=_MAIN | {'after': 'f' * 40}).raise_for_status().json()['trace_id']
        _wait_task(client, other, 'temporary')
        code = 202
        _wait_task(client, other, 'success')  # 另一个任务完成退避，表明处理器已运行过原任务的假设重试时间。
        assert _wait_task(client, trace, 'permanent') == rejected
        assert len(received) == 3 and received[0][2]['delivery_id'] == rejected['delivery_id']
        assert received[1][2] == received[2][2] != received[0][2]


def test_read_timeout_retries_with_same_delivery_id(serve, tmp_path):
    """已收到报文但超过 HTTP 响应时限时记为未知，重试确认成功仍沿用原投递标识。"""
    release = Event()
    responses = iter([None, 202])
    with _receiver(lambda: next(responses), release=release) as (url, received), serve() as client:
        try:
            _, trace = _send(client, tmp_path, url, [2])
            # 接收端仍未关闭连接，记录必然来自网关的等待超时，不是接收端主动断开。
            waiting = _wait_task(client, trace, 'unknown', timeout=8)
            assert len(received) == 1 and waiting['next_retry_at']
            assert waiting['attempts'][0]['http_status'] is None
        finally:
            release.set()
        done = _wait_task(client, trace, 'success')
        assert [a['status'] for a in done['attempts']] == ['unknown', 'success']
        assert [a['http_status'] for a in done['attempts']] == [None, 202]
        assert len(received) == 2 and received[0][2] == received[1][2]


def test_connection_refused_exhausts_schedule(serve, tmp_path):
    """占用但不监听端口制造连接失败；两次间隔分别相对上次结束计算，耗尽保留真实错误。"""
    with socket.socket() as sock, serve() as client:
        sock.bind(('127.0.0.1', 0))
        _, trace = _send(client, tmp_path, f'http://127.0.0.1:{sock.getsockname()[1]}/receive', [1, 2])
        waiting = _wait_task(client, trace, 'connection_error')
        assert waiting['next_retry_at']
        failed = _wait_task(client, trace, 'failed')
        assert failed['next_retry_at'] is None
        attempts = failed['attempts']
        assert [a['status'] for a in attempts] == ['connection_error'] * 3
        for previous, current, delay in zip(attempts, attempts[1:], [1, 2]):
            elapsed = datetime.fromisoformat(current['started_at']) - datetime.fromisoformat(previous['finished_at'])
            assert elapsed.total_seconds() >= delay


def test_retry_policy_and_unknown_in_browser(serve, tmp_path):
    """后台改策略后，实收无响应的任务展示未知、到期和最终失败，保留两次真实结果。"""
    with _receiver(None) as (url, received), serve() as client, sync_playwright() as playwright:
        _login(client, tmp_path)
        rule = _bind(client, url)
        _save_push(client, rule).raise_for_status()
        browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
        page = browser.new_page(viewport={'width': 390, 'height': 844})
        page.goto(str(client.base_url))
        page.get_by_label('管理员账号').fill(_ACCOUNT['username'])
        page.get_by_label('密码', exact=True).fill(_ACCOUNT['password'])
        page.get_by_role('button', name='登录', exact=True).click()
        field = page.get_by_label('重试间隔')
        expect(field).to_have_value('10, 30, 60, 300, 900')
        save = page.get_by_role('button', name='保存重试策略')
        field.fill('0')
        save.click()
        expect(page.get_by_role('alert')).to_contain_text('1–86400 秒')
        assert client.get(_POLICY).raise_for_status().json()['intervals_seconds'] == [10, 30, 60, 300, 900]
        field.fill('3')
        save.click()
        expect(page.get_by_text('修改重试策略', exact=True)).to_be_visible()
        assert yaml.safe_load((tmp_path / 'config/gateway.yaml').read_text())['retry_policy']['intervals_seconds'] == [3]
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        trace = _push(client, rule['source_id'], payload=_MAIN).raise_for_status().json()['trace_id']
        _wait_task(client, trace, 'unknown')
        page.get_by_role('link', name='事件记录').click()
        page.get_by_role('button', name='查看详情：').click()
        expect(page.get_by_text('下次重试', exact=True)).to_be_visible()
        expect(page.get_by_role('heading', name='投递任务 · 结果未知')).to_be_visible()
        _wait_task(client, trace, 'failed')
        page.get_by_role('button', name='刷新事件').click()
        expect(page.get_by_role('heading', name='投递任务 · 最终失败')).to_be_visible()
        expect(page.get_by_text('下次重试', exact=True)).to_have_count(0)
        expect(page.get_by_text('未能确认接收结果')).to_have_count(2)
        assert len(received) == 2 and received[0][2] == received[1][2]
        browser.close()
