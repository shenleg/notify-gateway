"""用真实 HTTP、受控接收端及网关进程核对主分支推送的完整处理结果。"""

import json
import os
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Event

import yaml
from playwright.sync_api import expect, sync_playwright

from test_channels import _create as _channel, _receiver
from test_sources import _ACCOUNT, _PUSH, _SECRET, _create as _source, _login, _push, _records

_MAIN = _PUSH | {'ref': 'refs/heads/main'}

_RULES = '/api/admin/rules'


def _push_route(binding):
    """将测试用来源、仓库、分支和渠道绑定转换为普通路由；缺少字段抛出 KeyError。"""
    return {'id': 'push_rule', 'enabled': binding['enabled'], 'source_id': binding['source_id'],
            'event_type': 'gitea.push', 'conditions': {'all': [
                {'field': field, 'op': 'eq', 'value': binding[field]} for field in ('repository', 'branch')]},
            'channel_ids': [binding['channel_id']], 'template_id': binding.get('template_id') or '', 'stop': False}


def _save_push(client, binding):
    """通过通用规则入口保存单条推送路由并返回 HTTP 响应；网络异常透传。"""
    return client.put(_RULES, json=[_push_route(binding)])


def _bind(client, url):
    """为管理会话创建事件源和指向 url 的渠道，返回启用表单；HTTP 错误透传。"""
    return {'enabled': True, 'source_id': _source(client), 'repository': 'lab/game', 'branch': 'main',
            'channel_id': _channel(client, url, auth='bearer', token='example-channel')}


def test_rule_configuration(serve, tmp_path):
    """空白实例没有内置规则，通用入口校验规则、保存启停并审计，不泄露凭据。"""
    with _receiver() as (url, received), serve() as client:
        assert client.get(_RULES).status_code == 401
        _login(client, tmp_path)
        assert client.get(_RULES).raise_for_status().json() == []
        assert client.get(_RULES + '/push').status_code == 404
        rule = _push_route(_bind(client, url))
        for invalid in [{'source_id': 'missing'}, {'channel_ids': ['missing']}, {'url': url}, {'enabled': 'true'}]:
            assert client.put(_RULES, json=[rule | invalid]).status_code == 422
        assert client.get(_RULES).json() == []
        for enabled in [True, False]:
            rules = [rule | {'enabled': enabled}]
            assert client.put(_RULES, json=rules).raise_for_status().json() == rules
            config = (tmp_path / 'config/gateway.yaml').read_text()
            assert client.get(_RULES).json() == yaml.safe_load(config)['rules'] == rules
            audit = client.get('/api/admin/audit').raise_for_status()
            for secret in (_SECRET, 'example-channel'):
                assert secret not in config + audit.text
        assert [row['action'] for row in audit.json()[:2]] == ['rules.update', 'rules.update']
        assert not received


def test_exact_binding(serve, tmp_path):
    """未启用、同名其他实例、错误仓库、其他分支及同名标签均不通知，保留各自原因。"""
    with _receiver() as (url, received), serve() as client:
        _login(client, tmp_path)
        form = _bind(client, url)
        source = form['source_id']
        _push(client, source, payload=_MAIN).raise_for_status()
        assert _records(client)[0]['status'] == 'unmatched'
        _save_push(client, form).raise_for_status()
        other = _source(client, '另一个实例')
        wrong = _MAIN | {'repository': {'id': 72, 'full_name': 'lab/other'}}
        for instance, payload, status, reason in [(other, _MAIN, 'unmatched', '事件源'),
                                                   (source, wrong, 'filtered', '条件'),
                                                   (source, _PUSH, 'filtered', '条件'),
                                                   (source, _MAIN | {'ref': 'refs/tags/main'}, 'filtered', '条件')]:
            _push(client, instance, payload=payload).raise_for_status()
            latest = _records(client)[0]
            assert latest['status'] == status and reason in latest['reason']
        assert not received


_DELIVERIES = '/api/admin/deliveries'


def _wait_task(client, trace, status, *, timeout=4):
    """等待管理会话中 trace 的唯一任务进入 status，返回任务；超出 timeout 秒或 HTTP 错误时抛出。"""
    # 默认必须在受控慢接收端的发送超时之前读到在途任务。
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        tasks = client.get(_DELIVERIES, params={'trace_id': trace}).raise_for_status().json()
        if tasks:
            [task] = tasks
            assert task['trace_id'] == trace
            if task['status'] == status:
                return task
        time.sleep(0.03)
    raise AssertionError(f'{trace} 未进入 {status}：{tasks}')


def test_concurrent_push_to_slow_receiver(serve, tmp_path):
    """响应尚未放行时并发重投均收到确认；唯一任务、通知及其尝试与实收请求一致。"""
    release = Event()
    with _receiver(release=release) as (url, received), serve() as client:
        _login(client, tmp_path)
        form = _bind(client, url)
        _save_push(client, form).raise_for_status()

        def report(_):
            """忽略序号，以不同请求编号上报同一 Push，返回 202 回执；网络或断言失败透传。"""
            response = _push(client, form['source_id'], payload=_MAIN)
            assert response.status_code == 202
            return response.json()

        try:
            with ThreadPoolExecutor(max_workers=8) as pool:
                receipts = list(pool.map(report, range(8)))
            [trace] = {r['trace_id'] for r in receipts}
            assert sum(not r['duplicate'] for r in receipts) == 1
            [event] = _records(client)
            assert event['status'] == 'matched' and event['duplicates'] == 7
            assert event['rule_results'] == [{'rule_id': 'push_rule', 'status': 'matched', 'reason': '已匹配'}]
            assert event['trace_id'] == trace
            sending = _wait_task(client, trace, 'sending')
            assert sending['address'] == url and sending['channel_id'] == form['channel_id']
        finally:
            release.set()
        task = _wait_task(client, trace, 'success')
        [(path, headers, body)] = received
        assert path == '/receive' and headers['Authorization'] == 'Bearer example-channel'
        assert task['delivery_id'] == sending['delivery_id'] != task['notification_id']
        assert body == {key: task[key] for key in ('notification_id', 'delivery_id', 'message')}
        for text in ('lab/game', 'main', 'alice', '推送', '修复启动'):
            assert text in body['message']
        [attempt] = task['attempts']
        assert attempt['status'] == 'success' and attempt['http_status'] == 202
        assert event['received_at'] <= task['created_at'] <= attempt['started_at'] <= attempt['finished_at']
        assert 'private-' not in str(task) and 'example-channel' not in str(task)
        client.post('/api/admin/logout').raise_for_status()
        assert client.get(_DELIVERIES).status_code == 401


def test_acknowledged_event_recovers_without_another_request(serve, tmp_path):
    """单条已确认事件的入队回滚不阻塞其他事件，解除故障后无需重投即补齐任务。"""
    with _receiver() as (url, received), serve() as client:
        _login(client, tmp_path)
        form = _bind(client, url)
        _save_push(client, form).raise_for_status()
        with closing(sqlite3.connect(tmp_path / 'data/gateway.sqlite3')) as db:
            # 入站必须成功，只阻断第一条事件的结算；已建任务也必须随事务回滚。
            db.execute("""CREATE TRIGGER transient_fault BEFORE UPDATE OF processed_at ON events
                          WHEN instr(old.envelope, 'planning-fault-fixture') > 0
                          BEGIN SELECT RAISE(ABORT, 'fixture: planning commit blocked'); END""")
            bad = _MAIN | {'head_commit': _MAIN['head_commit'] | {'message': 'planning-fault-fixture'}}
            trace = _push(client, form['source_id'], payload=bad).raise_for_status().json()['trace_id']
            good = _MAIN | {'after': 'c' * 40}
            good_trace = _push(client, form['source_id'], payload=good).raise_for_status().json()['trace_id']
            settled = _wait_task(client, good_trace, 'success')
            assert [body['delivery_id'] for _, _, body in received] == [settled['delivery_id']]
            db.execute('DROP TRIGGER transient_fault')
        task = _wait_task(client, trace, 'success')
        assert len(task['attempts']) == 1
        assert [body['delivery_id'] for _, _, body in received] == [settled['delivery_id'], task['delivery_id']]


def test_delivery_finish_recovers_without_resending(serve, tmp_path):
    """接收端已确认、结果暂时未能入库时，只重新结算，不发第二个请求。"""
    with _receiver() as (url, received), serve() as client:
        _login(client, tmp_path)
        form = _bind(client, url)
        _save_push(client, form).raise_for_status()
        with closing(sqlite3.connect(tmp_path / 'data/gateway.sqlite3')) as db:
            db.execute("""CREATE TRIGGER transient_fault BEFORE UPDATE OF status ON deliveries
                          WHEN new.status = 'success'
                          BEGIN SELECT RAISE(ABORT, 'fixture: delivery result blocked'); END""")
            trace = _push(client, form['source_id'], payload=_MAIN).raise_for_status().json()['trace_id']
            deadline = time.monotonic() + 4
            while time.monotonic() < deadline:
                errors = client.get('/api/admin/logs/system').raise_for_status().json()
                if any('投递队列存储暂不可用' in entry['message'] for entry in errors):
                    break
                time.sleep(0.03)
            else:
                raise AssertionError('未观察到投递结算存储故障')
            assert len(received) == 1
            db.execute('DROP TRIGGER transient_fault')
        task = _wait_task(client, trace, 'success')
        assert len(task['attempts']) == len(received) == 1
        assert client.get('/health/ready').raise_for_status().json()['processor'] == 'ok'


def test_kill_before_first_send(serve, tmp_path):
    """强停时分别存在已成功、在途、待首次发送的任务，重启只恢复待发项，保留原标识与正文。"""
    release = Event()
    with _receiver() as (url, received), _receiver(None, release=release) as (slow, blocked):
        with serve(crash=True) as client:
            _login(client, tmp_path)
            form = _bind(client, url)
            source = form['source_id']
            _save_push(client, form).raise_for_status()
            done = _push(client, source, payload=_MAIN).raise_for_status().json()['trace_id']
            successful = _wait_task(client, done, 'success')
            # 用另一受控端点占住发送线程，不依赖机器速度猜测进程的强停时刻。
            _save_push(client, form | {'channel_id': _channel(client, slow)}).raise_for_status()
            second = _MAIN | {'before': 'b' * 40, 'after': 'c' * 40}
            busy = _push(client, source, payload=second).raise_for_status().json()['trace_id']
            _wait_task(client, busy, 'sending')
            _save_push(client, form).raise_for_status()
            third = _MAIN | {'before': 'c' * 40, 'after': 'd' * 40,
                             'head_commit': {'message': '排队中的修复'}}
            receipt = _push(client, source, payload=third)
            assert receipt.status_code == 202
            trace = receipt.json()['trace_id']
            pending = _wait_task(client, trace, 'pending')
            assert not pending['attempts'] and len(received) == len(blocked) == 1
        release.set()
        assert len(received) == 1
        with serve() as client:
            client.post('/api/login', json=_ACCOUNT).raise_for_status()
            recovered = _wait_task(client, trace, 'success')
            assert recovered['delivery_id'] == pending['delivery_id']
            assert len(recovered['attempts']) == 1 and '排队中的修复' in pending['message']
            assert received[1][2] == {key: pending[key] for key in ('delivery_id', 'notification_id', 'message')}
            assert _wait_task(client, done, 'success') == successful
            [interrupted] = _wait_task(client, busy, 'unknown')['attempts']
            assert interrupted['status'] == 'unknown' and interrupted['finished_at']
            assert _push(client, source, payload=third).json() == {'trace_id': trace, 'duplicate': True}
        assert len(received) == 2 and len(blocked) == 1


def test_queued_task_cannot_reuse_another_endpoints_token(serve, tmp_path):
    """队列冻结旧地址，换址后的新令牌不得发往旧地址，也不能将旧任务改投新地址。"""
    release = Event()
    with (_receiver(release=release) as (old, received), _receiver() as (new, redirected),
          serve() as client):
        _login(client, tmp_path)
        form = _bind(client, old)
        _save_push(client, form).raise_for_status()
        try:
            first = _push(client, form['source_id'], payload=_MAIN).json()['trace_id']
            _wait_task(client, first, 'sending')
            second = _push(client, form['source_id'], payload=_MAIN | {'after': 'e' * 40}).json()['trace_id']
            _wait_task(client, second, 'pending')
            client.put(f"/api/admin/channels/{form['channel_id']}", json={
                'type': 'webhook', 'url': new, 'name': '迁移后', 'enabled': True,
                'auth': 'bearer', 'token': 'fictional-new-site'}).raise_for_status()
        finally:
            release.set()
        _wait_task(client, first, 'success')
        task = _wait_task(client, second, 'permanent')
        assert task['address'] == old and len(received) == 1 and not redirected
        assert '地址' in task['attempts'][0]['detail']


def test_rule_and_trace_in_browser(serve, tmp_path):
    """确认手机端的首个示例是代码推送，并追踪启用后实际被拒的请求。"""
    with _receiver(400) as (url, received), serve() as client, sync_playwright() as playwright:
        _login(client, tmp_path)
        form = _bind(client, url)
        browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
        page = browser.new_page(viewport={'width': 390, 'height': 844})
        page.goto(str(client.base_url))
        page.get_by_label('管理员账号').fill(_ACCOUNT['username'])
        page.get_by_label('密码', exact=True).fill(_ACCOUNT['password'])
        page.get_by_role('button', name='登录', exact=True).click()
        page.get_by_role('link', name='通知规则').click(timeout=4000)
        expect(page.get_by_role('heading', name='路由规则')).to_be_visible()
        expect(page.get_by_role('heading', name='主分支推送')).to_have_count(0)
        expect(page.get_by_label('选择规则示例')).not_to_be_visible()
        page.get_by_text('从示例创建', exact=True).click()
        examples = page.get_by_label('选择规则示例')
        expect(examples.locator('option[value]:not([value=""])').first).to_have_text('代码推送')
        examples.select_option(label='代码推送')
        card = page.get_by_role('group', name='第 1 条规则')
        enabled = card.get_by_label('启用此规则')
        expect(enabled).not_to_be_checked()
        expect(card.get_by_label('事件类型', exact=True)).to_have_value('gitea.push')
        conditions = card.get_by_label('组合条件（JSON）')
        assert yaml.safe_load(conditions.input_value()) == _push_route(form | {'repository': '组织名/仓库名'})['conditions']
        rule = _push_route(form) | {'id': 'gitea-push', 'template_id': 'gitea-push'}
        card.get_by_label('规则来源').select_option(form['source_id'])
        conditions.fill(json.dumps(rule['conditions']))
        card.get_by_role('checkbox', name='研发', exact=True).check()
        enabled.check()
        page.get_by_role('button', name='完成编辑').click()
        page.get_by_role('button', name='保存路由规则').click()
        expect(page.get_by_text('路由规则已保存')).to_be_visible()
        assert yaml.safe_load((tmp_path / 'config/gateway.yaml').read_text())['rules'] == [rule]
        page.reload()
        page.get_by_role('button', name='第 1 条规则设置：').click()
        expect(enabled).to_be_checked()
        page.get_by_role('button', name='完成编辑').click()
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        trace = _push(client, form['source_id'], payload=_MAIN).raise_for_status().json()['trace_id']
        task = _wait_task(client, trace, 'permanent')
        events = _records(client)
        client.post('/api/admin/channels/test', json={'channel_id': form['channel_id']}).raise_for_status()
        assert len(received) == 2 and received[1][2]['message'] == '通知网关测试消息'
        assert _records(client) == events and client.get(_DELIVERIES).json() == [task]
        page.get_by_role('link', name='事件记录').click()
        page.get_by_role('button', name='查看详情：').click()
        for text in (trace, received[0][2]['notification_id'], received[0][2]['delivery_id'], url,
                     'gitea-push · 已匹配', 'HTTP 400', '修复启动'):
            expect(page.get_by_text(text)).to_be_visible()
        assert 'example-channel' not in page.content() and 'private-' not in page.content()
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        browser.close()
