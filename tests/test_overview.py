"""通过真实 HTTP、宿主挂载和受控渠道区分网关与投递故障。"""

import os
import socket
import sqlite3
import time
from contextlib import closing
from threading import Event

from playwright.sync_api import expect, sync_playwright

from test_channels import _create as _channel, _receiver
from test_delivery import _MAIN, _RULE, _bind, _wait_task
from test_sources import _ACCOUNT, _login, _push

_OVERVIEW = '/api/admin/overview'

_READY = '/health/ready'


def test_overview_counts_tasks_not_requests(serve, tmp_path):
    """成功率只算今日创建且有明确结论的任务；重投、未匹配、测试发送和积压不稀释分母。"""
    release = Event()
    with (_receiver() as (ok, received), _receiver(400) as (bad, rejected),
          _receiver(release=release) as (slow, _), serve() as client):
        assert client.get(_OVERVIEW).status_code == 401
        _login(client, tmp_path)
        form = _bind(client, ok)
        source = form['source_id']
        client.post('/api/admin/channels/test', json={'channel_id': form['channel_id']}).raise_for_status()
        assert client.get(_OVERVIEW).json()['success_rate'] is None
        client.put(_RULE, json=form).raise_for_status()
        trace = _push(client, source, payload=_MAIN).json()['trace_id']
        _wait_task(client, trace, 'success')
        assert _push(client, source, payload=_MAIN).json()['duplicate']
        _push(client, source).raise_for_status()  # 未匹配另一个分支，仍是独立事件。
        client.put(_RULE, json=form | {'channel_id': _channel(client, bad)}).raise_for_status()
        failed = _push(client, source, payload=_MAIN | {'after': 'c' * 40}).json()['trace_id']
        _wait_task(client, failed, 'permanent')
        client.put(_RULE, json=form | {'channel_id': _channel(client, slow)}).raise_for_status()
        try:
            for revision, status in [('d', 'sending'), ('e', 'pending')]:
                push = _push(client, source, payload=_MAIN | {'after': revision * 40})
                _wait_task(client, push.json()['trace_id'], status)
            summary = client.get(_OVERVIEW).raise_for_status().json()
            assert summary['events'] == 5
            assert summary['succeeded'] == summary['failed'] == 1
            assert summary['completed'] == 2 and summary['success_rate'] == 50
            assert summary['backlog'] == 2
            assert len(received) == 2 and len(rejected) == 1
            assert 'example-channel' not in str(summary) and ok not in str(summary)
        finally:
            release.set()


def test_offline_channel_does_not_block_gateway(serve, tmp_path):
    """连接失败的渠道显示异常；仍待重试的任务只计积压，入站保持可用。"""
    with socket.socket() as offline, _receiver() as (ok, _), serve() as client:
        offline.bind(('127.0.0.1', 0))  # 保留端口但不监听，避免同机其他服务接管样例端点。
        url = f'http://127.0.0.1:{offline.getsockname()[1]}/receive'
        _login(client, tmp_path)
        client.put('/api/admin/retry-policy', json={'intervals_seconds': [60]}).raise_for_status()
        form = _bind(client, url)
        broken_id = form['channel_id']
        disabled_id = _channel(client, ok, enabled=False)
        healthy_id = _channel(client, ok)
        client.put(_RULE, json=form).raise_for_status()
        receipt = _push(client, form['source_id'], payload=_MAIN)
        task = _wait_task(client, receipt.raise_for_status().json()['trace_id'], 'connection_error')
        assert task['next_retry_at']
        assert client.get(_READY).raise_for_status().json()['ready']
        client.put(_RULE, json=form | {'channel_id': healthy_id}).raise_for_status()
        receipt = _push(client, form['source_id'], payload=_MAIN | {'after': 'c' * 40})
        assert receipt.status_code == 202
        _wait_task(client, receipt.json()['trace_id'], 'success')
        summary = client.get(_OVERVIEW).raise_for_status().json()
        assert summary['events'] == 2 and summary['backlog'] == 1
        assert summary['succeeded'] == summary['completed'] == 1 and summary['failed'] == 0
        assert summary['success_rate'] == 100
        states = {row['id']: row['status'] for row in summary['channels']}
        assert states == {broken_id: 'error', healthy_id: 'ok', disabled_id: 'disabled'}
        assert url not in str(summary)


def test_overview_in_browser(serve, tmp_path):
    """管理员从概览核对成功率分母、失败任务与渠道异常，窄屏不溢出。"""
    with _receiver() as (ok, _), _receiver(400) as (bad, _), serve() as client, sync_playwright() as p:
        _login(client, tmp_path)
        form = _bind(client, ok)
        client.put(_RULE, json=form).raise_for_status()
        trace = _push(client, form['source_id'], payload=_MAIN).raise_for_status().json()['trace_id']
        _wait_task(client, trace, 'success')
        broken_id = _channel(client, bad, name='离线样例')
        client.put(_RULE, json=form | {'channel_id': broken_id}).raise_for_status()
        trace = _push(client, form['source_id'], payload=_MAIN | {'after': 'c' * 40}).json()['trace_id']
        _wait_task(client, trace, 'permanent')
        browser = p.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
        page = browser.new_page(viewport={'width': 1280, 'height': 800})
        page.goto(str(client.base_url))
        page.get_by_label('管理员账号').fill(_ACCOUNT['username'])
        page.get_by_label('密码', exact=True).fill(_ACCOUNT['password'])
        page.get_by_role('button', name='登录', exact=True).click()
        page.get_by_role('link', name='概览', exact=True).click(timeout=4000)
        expect(page.get_by_role('heading', name='概览', exact=True)).to_be_visible()
        expect(page.get_by_text('50%', exact=True)).to_be_visible()
        expect(page.get_by_text('1 成功 / 2 已结算任务')).to_be_visible()
        expect(page.get_by_text('处理器运行中')).to_be_visible()
        expect(page.get_by_role('row').filter(has_text='离线样例')).to_contain_text('投递异常')
        for width in (1280, 390):
            page.set_viewport_size({'width': width, 'height': 844})
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            if directory := os.getenv('OVERVIEW_SCREENSHOT_DIR'):
                page.screenshot(path=f'{directory}/overview-{width}.png', full_page=True)
        browser.close()


def test_storage_outage_only_affects_readiness(serve, tmp_path):
    """数据挂载消失或只可读时，探针须在容器超时前返回 503，恢复后不必重启。"""
    with serve() as client:
        data = tmp_path / 'data'
        offline = data.rename(tmp_path / 'offline')
        try:
            assert client.get('/health/live').raise_for_status().json() == {'alive': True}
            result = client.get(_READY)
            assert result.status_code == 503
            assert result.json() == {'ready': False, 'config': 'unknown', 'storage': 'error', 'processor': 'ok'}
        finally:
            offline.rename(data)
        # 模拟另一个写事务长期持锁，单纯的 SELECT 检查会误报为就绪。
        with closing(sqlite3.connect(data / 'gateway.sqlite3')) as lock:
            lock.execute('BEGIN IMMEDIATE')
            result = client.get(_READY, timeout=3)
            assert result.status_code == 503 and result.json()['storage'] == 'error'
        assert client.get(_READY).raise_for_status().json()['ready']


def test_processor_recovers_after_lost_mount(serve, tmp_path):
    """回写结果时丢失数据挂载，恢复后无需重启且不能重新发送已获确认的请求。"""
    release = Event()
    with _receiver(release=release) as (url, received), serve() as client:
        _login(client, tmp_path)
        form = _bind(client, url)
        client.put(_RULE, json=form).raise_for_status()
        trace = _push(client, form['source_id'], payload=_MAIN).raise_for_status().json()['trace_id']
        _wait_task(client, trace, 'sending')
        data = tmp_path / 'data'
        offline = data.rename(tmp_path / 'offline')
        try:
            release.set()
            # 业务库失联时管理会话也无法认证；通过独立运行日志确认回写真正失败。
            with closing(sqlite3.connect(tmp_path / 'logs/runtime.sqlite3')) as runtime:
                deadline = time.monotonic() + 3
                while not runtime.execute("SELECT 1 FROM system WHERE message LIKE '投递队列存储暂不可用%'").fetchone():
                    assert time.monotonic() < deadline
                    time.sleep(0.03)
            result = client.get(_READY)
            assert result.status_code == 503
            assert result.json() == {'ready': False, 'storage': 'error', 'config': 'unknown', 'processor': 'ok'}
        finally:
            offline.rename(data)
        assert client.get('/health/live').is_success
        settled = _wait_task(client, trace, 'success')
        assert len(settled['attempts']) == len(received) == 1
        assert client.get(_READY).raise_for_status().json()['ready']
        assert client.get(_OVERVIEW).raise_for_status().json()['processor'] == 'ok'


def test_readiness_uses_effective_config(serve, tmp_path):
    """空配置可供首次接管；坏文件不替换有效版本，修复后解除回退提示。"""
    with serve() as client:
        path = tmp_path / 'config/gateway.yaml'
        valid = path.read_text()
        assert client.get(_READY).raise_for_status().json() == {
            'ready': True, 'config': 'ok', 'storage': 'ok', 'processor': 'ok'}
        path.write_text('gateway_name: [private-invalid')
        fallback = client.get(_READY).raise_for_status()
        assert fallback.json()['ready'] and fallback.json()['config'] == 'fallback'
        assert 'private-invalid' not in fallback.text
        path.write_text(valid)
        assert client.get(_READY).raise_for_status().json()['config'] == 'ok'
