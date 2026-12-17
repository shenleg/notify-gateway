"""通过离线命令、运行中的隔离网关与本机接收端演练主机迁移。"""

import os
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Event

import yaml
from playwright.sync_api import expect, sync_playwright

from test_channels import _create as _channel, _receiver
from test_delivery import _MAIN, _RULES, _bind, _push_route, _save_push, _wait_task
from test_sources import _ACCOUNT, _SECRET, _login, _push


def _run(action, source, target, *, success=True):
    """执行 action 从 source 到 target，返回命令输出；超时或退出状态与 success 不符时抛出。"""
    result = subprocess.run([sys.executable, '-m', 'gateway.backup', action, source, target],
                            capture_output=True, text=True, timeout=15)  # 锁竞争不能无限等待。
    output = result.stdout + result.stderr
    assert (result.returncode == 0) == success, output
    return output


def test_live_migration(serve, tmp_path):
    """并发换址换令牌时，恢复的配置版本、地址、凭据一致，旧会话失效且审计可查。"""
    home, snapshot, restored = (tmp_path / name for name in ('live', 'snapshot', 'restored'))
    with _receiver() as (url, received), serve(home=home) as client:
        _login(client, home)
        form = _bind(client, url)
        _save_push(client, form).raise_for_status()
        session = client.cookies['session']
        first = client.get('/api/admin/config').json()['version']
        stop = Event()

        def rotate():
            """持续通过表单原子替换地址和凭据，返回提交次数；HTTP 错误透传。"""
            count = 0
            while not stop.is_set():
                count += 1
                client.put(f"/api/admin/channels/{form['channel_id']}", json={
                    'type': 'webhook', 'name': '演练', 'enabled': True, 'auth': 'bearer',
                    'url': f'{url}/{count}', 'token': f'fictional-key-{count}'}).raise_for_status()
            return count

        with ThreadPoolExecutor(max_workers=1) as pool:
            writer = pool.submit(rotate)
            try:
                output = _run('backup', home, snapshot)
            finally:
                stop.set()
            count = writer.result()
        assert any(row['action'] == 'backup' for row in client.get('/api/admin/audit').json())
        output += _run('restore', snapshot, restored)
        with serve(home=restored) as clone:
            clone.cookies.set('session', session)
            assert clone.get('/api/admin/config').status_code == 401
            clone.cookies.clear()
            clone.post('/api/login', json=_ACCOUNT).raise_for_status()
            current = clone.get('/api/admin/config').raise_for_status().json()
            version = current['version'] - first
            assert not current['error'] and 0 < version <= count
            text = (restored / 'config/gateway.yaml').read_text()
            assert text == current['yaml'] == clone.get('/api/admin/config/export').text
            config = yaml.safe_load(text)
            assert config['rules'] == clone.get(_RULES).raise_for_status().json() == [_push_route(form)]
            assert config['channels'][0]['url'] == f'{url}/{version}'
            trace = _push(clone, form['source_id'], payload=_MAIN).raise_for_status().json()['trace_id']
            _wait_task(clone, trace, 'success')
            [(path, headers, _)] = received
            assert path == f'/receive/{version}' and headers['Authorization'] == f'Bearer fictional-key-{version}'
            audit = clone.get('/api/admin/audit').json()
            assert any(row['action'] == 'restore' and row['success'] for row in audit)
            assert len(clone.get('/api/admin/logs/system').json()) >= 2
            for secret in (_SECRET, 'fictional-key-', session, _ACCOUNT['password']):
                assert secret not in output + text + str(audit)
    for root in (snapshot, restored):
        assert root.stat().st_mode & 0o777 == 0o700
        for path in root.rglob('*'):
            if path.is_file():
                assert path.stat().st_mode & 0o077 == 0
                if 'credentials' not in path.parts:
                    assert _SECRET.encode() not in path.read_bytes()
                    assert b'fictional-key-' not in path.read_bytes()
        assert not (root / 'credentials/bootstrap').exists()


def test_no_history_redelivery(serve, tmp_path):
    """原机在快照后发完积压，恢复与再次启动均不得重发成功、未知、在途或待发任务。"""
    home, snapshot, restored = (tmp_path / name for name in ('live', 'snapshot', 'restored'))
    release = Event()
    with (_receiver() as (url, received), _receiver(None) as (silent, unconfirmed),
          _receiver(release=release) as (slow, blocked)):
        with serve(home=home) as client:
            _login(client, home)
            form = _bind(client, url)
            source = form['source_id']

            def send(channel, suffix, status):
                """向 channel 上报带唯一 suffix 的推送，返回到达 status 的任务；请求错误或超时抛出。"""
                _save_push(client, form | {'channel_id': channel}).raise_for_status()
                receipt = _push(client, source, payload=_MAIN | {'after': suffix * 40})
                return _wait_task(client, receipt.raise_for_status().json()['trace_id'], status)

            done = send(form['channel_id'], 'b', 'success')
            unknown = send(_channel(client, silent), 'c', 'unknown')
            assert unknown['next_retry_at']  # 原机的自动重试时间不能带入恢复后的调度。
            try:
                sending = send(_channel(client, slow), 'd', 'sending')
                pending = send(form['channel_id'], 'e', 'pending')
                _run('backup', home, snapshot)
            finally:
                release.set()
            _wait_task(client, pending['trace_id'], 'success')
        assert len(received) == 2 and len(blocked) == len(unconfirmed) == 1
        output = _run('restore', snapshot, restored)
        assert '可能已发送' in output and '3' in output
        for _ in range(2):
            with serve(home=restored) as clone:
                clone.post('/api/login', json=_ACCOUNT).raise_for_status()
                assert _push(clone, source, payload=_MAIN | {'after': 'e' * 40}).json() == {
                    'trace_id': pending['trace_id'], 'duplicate': True}
                assert _wait_task(clone, done['trace_id'], 'success')['attempts'] == done['attempts']
                for original in (pending, sending, unknown):
                    held = _wait_task(clone, original['trace_id'], 'recovery_hold')
                    assert held['recovery_status'] == original['status']
                    assert held['next_retry_at'] is None
                    for key in ('delivery_id', 'address', 'message'):
                        assert held[key] == original[key]
                    if original is sending:
                        [attempt] = held['attempts']
                        assert attempt['status'] == 'unknown' and '恢复' in attempt['detail']
                    else:
                        assert held['attempts'] == original['attempts']
        with serve(home=restored) as clone, sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
            page = browser.new_page()
            page.goto(str(clone.base_url))
            page.get_by_label('管理员账号').fill(_ACCOUNT['username'])
            page.get_by_label('密码', exact=True).fill(_ACCOUNT['password'])
            page.get_by_role('button', name='登录', exact=True).click()
            expect(page.get_by_text('恢复备份', exact=True)).to_be_visible()
            page.get_by_role('link', name='事件记录').click()
            page.get_by_role('button', name='查看详情：').first.click()
            expect(page.get_by_text(pending['delivery_id'])).to_be_visible()
            expect(page.get_by_text('备份时：待发送', exact=False)).to_be_visible()
            expect(page.get_by_text('核对接收端', exact=False)).to_be_visible()
            browser.close()
        assert len(received) == 2 and len(blocked) == len(unconfirmed) == 1


def test_retry_requires_explicit_selection(serve, tmp_path):
    """管理员确认一个投递标识才安排一次原任务尝试，未选项和已成功项不受影响。"""
    home, snapshot, restored = (tmp_path / name for name in ('live', 'snapshot', 'restored'))
    release = Event()
    with _receiver() as (url, received), _receiver(release=release) as (blocked_url, blocked):
        with serve(home=home) as client:
            _login(client, home)
            form = _bind(client, url)
            source = form['source_id']
            _save_push(client, form).raise_for_status()
            done_trace = _push(client, source, payload=_MAIN).raise_for_status().json()['trace_id']
            done = _wait_task(client, done_trace, 'success')
            try:
                _save_push(client, form | {'channel_id': _channel(client, blocked_url)}).raise_for_status()
                in_flight = _push(client, source, payload=_MAIN | {'after': 'd' * 40}).json()['trace_id']
                _wait_task(client, in_flight, 'sending')
                _save_push(client, form).raise_for_status()
                queued = _push(client, source, payload=_MAIN | {'after': 'e' * 40}).json()['trace_id']
                task = _wait_task(client, queued, 'pending')
                _run('backup', home, snapshot)
            finally:
                release.set()
            _wait_task(client, queued, 'success')
        assert len(received) == 2 and len(blocked) == 1
        _run('restore', snapshot, restored)
        with serve(home=restored) as clone:
            url = f"/api/admin/deliveries/{task['delivery_id']}/recovery-retry"
            assert clone.post(url).status_code == 401
            clone.post('/api/login', json=_ACCOUNT).raise_for_status()
            assert clone.post(url).status_code == 422
            assert clone.post(url, json={'confirm': False}).status_code == 422
            assert clone.post(f"/api/admin/deliveries/{done['delivery_id']}/recovery-retry",
                              json={'confirm': True}).status_code == 409
            assert not _wait_task(clone, queued, 'recovery_hold')['attempts']
            assert len(received) == 2 and len(blocked) == 1
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
                page = browser.new_page()
                page.goto(str(clone.base_url))
                page.get_by_label('管理员账号').fill(_ACCOUNT['username'])
                page.get_by_label('密码', exact=True).fill(_ACCOUNT['password'])
                page.get_by_role('button', name='登录', exact=True).click()
                page.get_by_role('link', name='事件记录').click()
                page.get_by_role('button', name='查看详情：').first.click()
                action = page.get_by_role('button', name='再次尝试此任务')
                confirmation = page.get_by_role('alertdialog', name='再次尝试投递？')
                action.click()
                expect(confirmation.get_by_role('button', name='取消')).to_be_focused()
                page.keyboard.press('Escape')
                expect(confirmation).to_have_count(0)
                expect(action).to_be_focused()
                assert not _wait_task(clone, queued, 'recovery_hold')['attempts']
                action.click()
                with page.expect_response(lambda response: response.url.endswith(url)) as confirmed:
                    confirmation.get_by_role('button', name='确认再次尝试').click()
                assert confirmed.value.status == 202
                expect(action).to_have_count(0)
                browser.close()
            assert clone.post(url, json={'confirm': True}).status_code == 409
            retried = _wait_task(clone, queued, 'success')
            assert len(retried['attempts']) == 1 and retried['recovery_status'] == 'pending'
            assert _wait_task(clone, done_trace, 'success')['attempts'] == done['attempts']
            assert _wait_task(clone, in_flight, 'recovery_hold')['recovery_status'] == 'sending'
            audit = clone.get('/api/admin/audit').raise_for_status().json()
            assert [(row['actor'], row['success']) for row in audit if row['action'] == 'restore.retry'] == [
                (_ACCOUNT['username'], True)]
        assert len(received) == 3 and len(blocked) == 1
        assert received[2][2] == received[1][2]


def test_confirmed_recovery_attempt_does_not_restart_automatic_retry(serve, tmp_path):
    """一次确认只放行一次投递，即使再次暂时失败且原机策略还有重试次数。"""
    home, snapshot, restored = (tmp_path / name for name in ('live', 'snapshot', 'restored'))
    with _receiver(503) as (url, received):
        with serve(home=home) as client:
            _login(client, home)
            # 原机的第一次重试延后，若恢复后错误地继续旧策略，第二次很快就会到期。
            client.put('/api/admin/retry-policy', json={'intervals_seconds': [60, 1]}).raise_for_status()
            form = _bind(client, url)
            _save_push(client, form).raise_for_status()
            trace = _push(client, form['source_id'], payload=_MAIN).raise_for_status().json()['trace_id']
            original = _wait_task(client, trace, 'temporary')
            assert original['next_retry_at'] and len(received) == 1
            _run('backup', home, snapshot)
        _run('restore', snapshot, restored)
        with serve(home=restored) as clone:
            clone.post('/api/login', json=_ACCOUNT).raise_for_status()
            assert len(received) == 1
            retry_url = f"/api/admin/deliveries/{original['delivery_id']}/recovery-retry"
            with ThreadPoolExecutor(max_workers=2) as pool:
                confirmations = list(pool.map(lambda _: clone.post(retry_url, json={'confirm': True}), range(2)))
            assert sorted(response.status_code for response in confirmations) == [202, 409]
            outcome = _wait_task(clone, trace, 'temporary')
            assert outcome['next_retry_at'] is None
            resend = clone.post('/api/admin/deliveries/resend', json={'trace_id': trace}).raise_for_status().json()
            assert resend == {'queued': [], 'skipped': [
                {'delivery_id': original['delivery_id'], 'reason': 'recovery_confirmed'}]}
            assert outcome['resend_blocked_reason'] == 'recovery_confirmed'
            assert len(outcome['attempts']) == len(received) == 2
            assert outcome['attempts'][0] == original['attempts'][0]
            assert outcome['attempts'][1]['http_status'] == 503
            assert received[0][2] == received[1][2]


def test_pending_event_stays_held_after_restore(serve, tmp_path):
    """入站已确认、尚未结算的事件在恢复后不会建任务；核对理由与去重回执。"""
    home, snapshot, restored = (tmp_path / name for name in ('live', 'snapshot', 'restored'))
    with _receiver() as (url, received), serve(home=home) as client:
        _login(client, home)
        form = _bind(client, url)
        _save_push(client, form).raise_for_status()
        # 只在虚构来源注入持久化故障，卡在入站事务与异步结算之间；不通过数据库验证结果。
        with closing(sqlite3.connect(home / 'data/gateway.sqlite3')) as db, db:
            db.execute("""CREATE TRIGGER drill_block_match BEFORE UPDATE OF status ON events
                          WHEN NEW.status = 'matched'
                          BEGIN SELECT RAISE(ABORT, 'drill'); END""")
        payload = _MAIN | {'after': 'f' * 40}
        # 回执后的故障会关闭入站连接；不要让管理查询复用这条正在关闭的连接。
        trace = _push(client, form['source_id'], payload=payload,
                      headers={'Connection': 'close'}).raise_for_status().json()['trace_id']
        [event] = client.get('/api/admin/events').raise_for_status().json()
        assert event['status'] == 'pending' and event['trace_id'] == trace
        _run('backup', home, snapshot)
    output = _run('restore', snapshot, restored)
    assert '1 个待处理事件' in output
    with serve(home=restored) as clone:
        clone.post('/api/login', json=_ACCOUNT).raise_for_status()
        assert _push(clone, form['source_id'], payload=payload).raise_for_status().json() == {
            'trace_id': trace, 'duplicate': True}
        [held] = clone.get('/api/admin/events').raise_for_status().json()
        assert held['trace_id'] == trace and held['status'] == 'recovery_hold'
        assert '原机可能已发送' in held['reason']
        assert clone.get('/api/admin/deliveries').raise_for_status().json() == []
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
            page = browser.new_page()
            page.goto(str(clone.base_url))
            page.get_by_label('管理员账号').fill(_ACCOUNT['username'])
            page.get_by_label('密码', exact=True).fill(_ACCOUNT['password'])
            page.get_by_role('button', name='登录', exact=True).click()
            page.get_by_role('link', name='事件记录').click()
            expect(page.get_by_role('region', name='最近接收').get_by_text('恢复后待核对', exact=True)).to_be_visible()
            page.get_by_role('button', name='查看详情：').click()
            expect(page.get_by_text('原机可能已发送', exact=False)).to_be_visible()
            expect(page.get_by_role('button', name='再次尝试此任务')).to_have_count(0)
            browser.close()
    assert not received


def test_failed_restore_never_publishes_unfrozen_database(serve, tmp_path):
    """恢复中途无法冻结历史时，失败目录不能暴露未经处理的业务库。"""
    home, snapshot, restored = (tmp_path / name for name in ('live', 'snapshot', 'restored'))
    with serve(home=home) as client:
        _login(client, home)
        # 模拟来源数据库与当前恢复器不兼容，迫使恢复在复制之后失败。
        with closing(sqlite3.connect(home / 'data/gateway.sqlite3')) as db, db:
            db.execute('ALTER TABLE attempts RENAME TO future_attempts')
        _run('backup', home, snapshot)
    _run('restore', snapshot, restored, success=False)
    assert not (restored / 'data/gateway.sqlite3').exists()


def test_reject_incomplete_or_existing(serve, tmp_path):
    """跨主机传输截断凭据时拒绝恢复；快照和运行目录都不允许覆盖，包括空目录。"""
    home, snapshot, restored = (tmp_path / name for name in ('live', 'snapshot', 'restored'))
    with serve(home=home) as client:
        _login(client, home)
        _run('backup', home, snapshot)
        empty = tmp_path / 'occupied'
        empty.mkdir()
        for action, source in [('backup', home), ('restore', snapshot)]:
            _run(action, source, empty, success=False)
            assert not list(empty.iterdir())
        [credentials] = (snapshot / 'credentials').iterdir()
        credentials.write_bytes(credentials.read_bytes()[:-1])
        result = _run('restore', snapshot, restored, success=False)
        assert '校验' in result and 'Traceback' not in result
        assert not restored.exists()
