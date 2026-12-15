"""通过真实上报、受控接收端和管理后台验证事件追踪。"""

import os
import time

from playwright.sync_api import expect, sync_playwright

from test_channels import _receiver
from test_delivery import _MAIN, _RULE, _bind, _wait_task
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
        client.put(_RULE, json=form).raise_for_status()
        client.put('/api/admin/retry-policy', json={'intervals_seconds': [1]}).raise_for_status()
        filtered = _push(client, form['source_id'], payload=_MAIN | {'ref': 'refs/heads/other'}).json()['trace_id']
        sent = _push(client, form['source_id'], payload=_MAIN).json()['trace_id']
        task = _wait_task(client, sent, 'failed')
        criteria = {'source_type': 'gitea', 'source_id': form['source_id'], 'type': 'gitea.push',
                    'repository': 'lab/game', 'actor': 'alice', 'rule_id': 'push_rule'}
        filters = criteria | {'channel_id': form['channel_id'], 'target': url, 'delivery_status': 'failed'}
        assert [row['trace_id'] for row in client.get(_EVENTS, params=filters).raise_for_status().json()] == [sent]
        assert [row['delivery_id'] for row in client.get(_DELIVERIES, params=filters).raise_for_status().json()] == [task['delivery_id']]
        assert client.get(_DELIVERIES, params=filters | {'event_status': 'unmatched'}).json() == []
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
        client.put(_RULE, json=form).raise_for_status()
        trace = _push(client, form['source_id'], payload=_MAIN | {'secret': 'fictional-raw-secret'}).json()['trace_id']
        _wait_task(client, trace, 'permanent')
        browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
        page = browser.new_page(viewport={'width': 390, 'height': 844})
        page.goto(str(client.base_url))
        page.get_by_label('管理员账号').fill(_ACCOUNT['username'])
        page.get_by_label('密码', exact=True).fill(_ACCOUNT['password'])
        page.get_by_role('button', name='登录', exact=True).click()
        for label in ('事件记录', '投递记录'):
            page.get_by_role('link', name=label, exact=True).click(timeout=4000)
            expect(page.get_by_role('heading', name=label, exact=True)).to_be_visible()
            page.get_by_label('仓库', exact=True).fill('不存在')
            page.get_by_label('操作人', exact=True).fill('alice')
            page.get_by_role('button', name='筛选', exact=True).click()
            expect(page.get_by_text('暂无' + ('事件' if label == '事件记录' else '投递任务'))).to_be_visible()
            page.get_by_label('仓库', exact=True).fill('lab/game')
            page.get_by_role('button', name='筛选', exact=True).click()
            page.get_by_role('button', name='查看时间线').click()
            section = page.get_by_role('region', name='处理时间线')
            expect(section.get_by_text(trace, exact=True)).to_be_visible()
            expect(section.get_by_text('HTTP 400', exact=False)).to_be_visible()
            expect(section.get_by_text('关联访问日志', exact=False)).to_be_visible()
            section.get_by_text('原始报文（脱敏）').click()
            expect(section.get_by_text('"secret": "***"', exact=False)).to_be_visible()
            assert 'fictional-raw-secret' not in page.content()
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        browser.close()
