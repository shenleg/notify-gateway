"""通过真实上报、受控接收端和管理后台验证事件追踪。"""

import csv
import io
import json
import os
import time

from playwright.sync_api import expect, sync_playwright

from test_channels import _receiver
from test_delivery import _MAIN, _bind, _save_push, _wait_task
from test_sources import _ACCOUNT, _create, _login, _push

_EVENTS = '/api/admin/events'
_DELIVERIES = '/api/admin/deliveries'


def test_unmatched_trace_redacts_original_and_parsed_payload(serve, tmp_path):
    """未匹配事件可追踪，且取消额外脱敏设置后也不能恢复入站敏感值。"""
    with serve() as client:
        _login(client, tmp_path)
        source = _create(client)
        settings = '/api/admin/logs/settings'
        client.put(settings, json={'sensitive_fields': ['badge']}).raise_for_status()
        payload = _MAIN | {'extra': {'badge': 'fictional-badge', 'authorization': 'fictional-secret', 'build': 72}}
        trace = _push(client, source, payload=payload).raise_for_status().json()['trace_id']
        assert _push(client, source, payload=payload).json() == {'trace_id': trace, 'duplicate': True}
        client.put(settings, json={'sensitive_fields': []}).raise_for_status()
        path = f'{_EVENTS}/{trace}/timeline'
        for _ in range(50):
            response = client.get(path).raise_for_status()
            result = response.json()
            if result['event']['status'] != 'pending' and any(
                step['kind'] == 'access' for step in result['steps']
            ):
                break
            time.sleep(0.02)
        assert result['raw']['extra'] == {'badge': '***', 'authorization': '***', 'build': 72}
        assert result['parsed']['repository'] == 'lab/game' and 'extra' not in result['parsed']
        assert not result['deliveries'] and result['event']['trace_id'] == trace
        assert {step['kind'] for step in result['steps']} >= {'received', 'rule', 'duplicate', 'access'}
        assert result['rule']['outcome'] == 'unmatched'
        assert 'fictional-badge' not in response.text and 'fictional-secret' not in response.text
        assert client.get(f'{_EVENTS}/absent/timeline').status_code == 404
        client.post('/api/admin/logout').raise_for_status()
        assert client.get(path).status_code == 401


def test_combined_filters_and_attempt_history(serve, tmp_path):
    """同一追踪记录串联重试响应，事件和投递可组合筛选且不会混淆状态。"""
    with _receiver(503) as (url, received), serve() as client:
        _login(client, tmp_path)
        form = _bind(client, url)
        _save_push(client, form).raise_for_status()
        client.put('/api/admin/retry-policy', json={'intervals_seconds': [1]}).raise_for_status()
        filtered = _push(client, form['source_id'], payload=_MAIN | {'ref': 'refs/heads/other'}).json()['trace_id']
        sent = _push(client, form['source_id'], payload=_MAIN).json()['trace_id']
        task = _wait_task(client, sent, 'failed')
        criteria = {'source_type': 'gitea', 'source_id': form['source_id'], 'type': 'gitea.push',
                    'repository': 'lab/game', 'actor': 'alice', 'rule_id': 'push_rule'}
        filters = criteria | {'channel_id': form['channel_id'], 'target': url, 'delivery_status': 'failed'}
        assert [row['trace_id'] for row in client.get(_EVENTS, params=filters).raise_for_status().json()] == [sent]
        assert [row['delivery_id'] for row in client.get(_DELIVERIES, params=filters).raise_for_status().json()] == [task['delivery_id']]
        assert client.get(_DELIVERIES, params=filters | {'event_status': 'filtered'}).json() == []
        [entry] = client.get(_EVENTS, params=criteria | {'event_outcome': 'filtered'}).raise_for_status().json()
        assert entry['trace_id'] == filtered
        timeline = client.get(f"{_DELIVERIES}/{task['delivery_id']}/timeline").raise_for_status().json()
        assert timeline == client.get(f'{_EVENTS}/{sent}/timeline').raise_for_status().json()
        assert [step['http_status'] for step in timeline['steps'] if step['kind'] == 'attempt'] == [503, 503]
        assert len(received) == 2 and '修复启动' in timeline['deliveries'][0]['message']


def test_timeline_from_both_admin_pages(serve, tmp_path):
    """管理员组合筛选记录，从事件及投递入口查看同一条脱敏时间线。"""
    with _receiver(400) as (url, _), serve() as client, sync_playwright() as playwright:
        _login(client, tmp_path)
        form = _bind(client, url)
        _save_push(client, form).raise_for_status()
        trace = _push(client, form['source_id'], payload=_MAIN | {'secret': 'fictional-raw-secret'}).json()['trace_id']
        _wait_task(client, trace, 'permanent')
        browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
        page = browser.new_page(viewport={'width': 390, 'height': 844})
        policy_errors = []
        page.on('console', lambda message: policy_errors.append(message.text)
                if 'Content Security Policy' in message.text else None)
        page.goto(str(client.base_url))
        page.get_by_label('管理员账号').fill(_ACCOUNT['username'])
        page.get_by_label('密码', exact=True).fill(_ACCOUNT['password'])
        page.get_by_role('button', name='登录', exact=True).click()
        for label in ('事件记录', '投递记录'):
            page.get_by_role('link', name=label, exact=True).click(timeout=4000)
            expect(page.get_by_role('heading', name=label, exact=True)).to_be_visible()
            page.get_by_role('button', name='更多筛选').click()
            page.get_by_label('仓库', exact=True).fill('不存在')
            page.get_by_label('操作人', exact=True).fill('alice')
            page.get_by_role('button', name='筛选', exact=True).click()
            expect(page.get_by_text('暂无' + ('事件' if label == '事件记录' else '投递任务'))).to_be_visible()
            page.get_by_label('仓库', exact=True).fill('lab/game')
            page.get_by_role('button', name='筛选', exact=True).click()
            page.get_by_role('button', name='查看详情：').click()
            page.get_by_role('button', name='查看时间线').click()
            section = page.get_by_role('region', name='处理时间线')
            expect(section.get_by_text(trace, exact=True)).to_be_visible()
            expect(section.get_by_text('HTTP 400', exact=False)).to_be_visible()
            expect(section.get_by_text('关联访问日志', exact=False)).to_be_visible()
            section.get_by_text('原始报文（脱敏）').click()
            expect(section.get_by_text('"secret": "***"', exact=False)).to_be_visible()
            assert 'fictional-raw-secret' not in page.content()
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            expect(page.get_by_role('dialog', name='处理时间线')).to_be_visible()
            page.keyboard.press('Escape')
            expect(section).to_have_count(0)
            expect(page.get_by_role('button', name='查看时间线')).to_be_focused()
        assert not policy_errors
        browser.close()


def test_filtered_event_export_ignores_pagination_and_protects_csv_cells(serve, tmp_path):
    """从真实上报验证关键词先于分页、导出包含全部命中并脱敏。"""
    with serve() as client:
        _login(client, tmp_path)
        source = _create(client)
        client.put('/api/admin/logs/settings', json={'sensitive_fields': ['actor', 'login']}).raise_for_status()
        traces = []
        for index, repository in enumerate(('=案例-Alpha', '+案例-Beta', '其他仓库'), 1):
            payload = _MAIN | {'repository': {'id': index, 'full_name': repository}, 'after': str(index) * 40}
            traces.append(_push(client, source, payload=payload).raise_for_status().json()['trace_id'])
        params = {'q': '案例', 'source_id': source, 'from': '2000-01-01T00:00:00Z',
                  'to': '2100-01-01T00:00:00Z', 'page': 1, 'page_size': 1}
        first = client.get(_EVENTS, params=params).raise_for_status().json()
        assert first['has_more'] and [r['trace_id'] for r in first['items']] == [traces[1]]
        second = client.get(_EVENTS, params=params | {'page': 2}).raise_for_status().json()
        assert not second['has_more'] and [r['trace_id'] for r in second['items']] == [traces[0]]
        exported = client.get(f'{_EVENTS}/export', params=params | {'format': 'json'}).raise_for_status()
        assert [r['trace_id'] for r in exported.json()] == traces[1::-1]
        assert all(r['actor'] == '***' for r in exported.json())
        assert 'alice' not in exported.text
        assert not client.get(_EVENTS, params=params | {'q': 'alice'}).json()['items']
        assert not client.get(_EVENTS, params=params | {'from': '2099-12-31T00:00:00Z'}).json()['items']
        assert client.get(_EVENTS, params=params | {'from': 'not-a-time'}).status_code == 422
        response = client.get(f'{_EVENTS}/export', params=params | {'format': 'csv'}).raise_for_status()
        assert 'attachment' in response.headers['content-disposition']
        rows = list(csv.DictReader(io.StringIO(response.text.lstrip('\ufeff'))))
        assert [r['repository'] for r in rows] == ["'+案例-Beta", "'=案例-Alpha"]
        assert 'alice' not in response.text


def test_delivery_export_keeps_combined_filters_and_redacts_historical_message(serve, tmp_path):
    """投递导出保留处理结果与投递状态，并遮盖旧任务的自定义敏感字段。"""
    with _receiver(400) as (url, received), serve() as client:
        _login(client, tmp_path)
        form = _bind(client, url)
        _save_push(client, form).raise_for_status()
        traces = []
        for suffix in ('b', 'c'):
            trace = _push(client, form['source_id'], payload=_MAIN | {'after': suffix * 40}).json()['trace_id']
            _wait_task(client, trace, 'permanent')
            traces.append(trace)
        assert len(received) == 2
        client.put('/api/admin/logs/settings', json={'sensitive_fields': ['message']}).raise_for_status()
        filters = {'event_outcome': 'matched', 'delivery_status': 'permanent', 'channel_id': form['channel_id'],
                   'from': '2000-01-01T00:00:00Z', 'q': url, 'page': 1, 'page_size': 1}
        page = client.get(_DELIVERIES, params=filters).raise_for_status().json()
        assert page['has_more'] and [row['trace_id'] for row in page['items']] == [traces[1]]
        for format_ in ('json', 'csv'):
            response = client.get(f'{_DELIVERIES}/export', params=filters | {'format': format_}).raise_for_status()
            rows = response.json() if format_ == 'json' else list(csv.DictReader(io.StringIO(response.text.lstrip('\ufeff'))))
            assert [row['trace_id'] for row in rows] == traces[::-1]
            assert all(row['message'] == '***' for row in rows)
            assert '修复启动' not in response.text and 'example-channel' not in response.text
        assert not client.get(_DELIVERIES, params=filters | {'event_outcome': 'unmatched'}).json()['items']
        combined = (filters | {'q': 'lab/game'})
        exported = client.get(f'{_EVENTS}/export', params=combined).raise_for_status().json()
        assert [row['trace_id'] for row in exported] == traces[::-1]


def test_browser_filters_copies_and_downloads_events(serve, tmp_path):
    """从后台筛选和高亮事件，复制折叠详情并下载脱敏结果。"""
    with serve() as client, sync_playwright() as playwright:
        _login(client, tmp_path)
        source = _create(client)
        client.put('/api/admin/logs/settings', json={'sensitive_fields': ['login', 'actor']}).raise_for_status()
        for index, repository in enumerate(('lab/Needle', 'lab/Other'), 1):
            payload = _MAIN | {'repository': {'id': index, 'full_name': repository}, 'after': str(index) * 40}
            _push(client, source, payload=payload).raise_for_status()
        browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
        page = browser.new_page(permissions=['clipboard-read', 'clipboard-write'])
        page.goto(str(client.base_url))
        page.get_by_label('管理员账号').fill(_ACCOUNT['username'])
        page.get_by_label('密码', exact=True).fill(_ACCOUNT['password'])
        page.get_by_role('button', name='登录', exact=True).click()
        page.get_by_role('link', name='事件记录', exact=True).click()
        page.get_by_role('button', name='暂停自动刷新').click()
        page.get_by_role('button', name='最近 1 小时').click()
        page.get_by_label('关键词', exact=True).fill('needle')
        page.get_by_role('button', name='筛选', exact=True).click()
        page.get_by_role('button', name='查看详情：lab/Needle').click()
        expect(page.get_by_role('heading', name='lab/Needle').locator('mark')).to_have_text('Needle')
        expect(page.get_by_role('button', name='查看详情：lab/Other')).to_have_count(0)
        page.get_by_text('记录 JSON', exact=True).click()
        expect(page.get_by_text('"actor": "***"', exact=False)).to_be_visible()
        page.get_by_role('button', name='复制 JSON', exact=True).click()
        expect(page.get_by_text('已复制', exact=True)).to_be_visible()
        assert json.loads(page.evaluate('navigator.clipboard.readText()'))['repository'] == 'lab/Needle'
        assert 'alice' not in page.evaluate('navigator.clipboard.readText()')
        assert 'alice' not in page.content()
        export_menu = page.get_by_role('button', name='导出记录')
        export_menu.press('Enter')
        expect(page.get_by_role('menuitem', name='导出 CSV')).to_be_focused()
        page.keyboard.press('ArrowDown')
        expect(page.get_by_role('menuitem', name='导出 JSON')).to_be_focused()
        with page.expect_download() as download:
            page.keyboard.press('Enter')
        records = json.loads(download.value.path().read_text())
        assert [row['repository'] for row in records] == ['lab/Needle']
        assert 'alice' not in download.value.path().read_text()
        export_menu.click()
        with page.expect_download() as csv_download:
            page.get_by_role('menuitem', name='导出 CSV').click()
        csv_text = csv_download.value.path().read_text(encoding='utf-8-sig')
        assert [row['repository'] for row in csv.DictReader(io.StringIO(csv_text))] == ['lab/Needle']
        assert 'alice' not in csv_text
        browser.close()
