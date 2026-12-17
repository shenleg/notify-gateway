"""经真实网关和受控接收端验证规则模拟与测试发送的隔离。"""

import json
import os
import sqlite3
from contextlib import closing

from playwright.sync_api import expect, sync_playwright

from test_channels import _create, _receiver
from test_delivery import _bind, _DELIVERIES, _MAIN, _wait_task
from test_rules import _rule, _RULES
from test_sources import _ACCOUNT, _login, _push, _records

_SIMULATE = _RULES + '/simulate'


def test_simulation_does_not_claim_event_or_save_rules(serve, tmp_path):
    """历史与粘贴信封都能试算未保存的规则，且不写配置、事件或正式投递。"""
    with _receiver() as (url, received), serve() as client:
        assert client.post(_SIMULATE, json={}).status_code == 401
        _login(client, tmp_path)
        binding = _bind(client, url)
        client.put('/api/admin/logs/settings', json={'sensitive_fields': ['event_id']}).raise_for_status()
        config = (tmp_path / 'config/gateway.yaml').read_bytes()
        source = binding['source_id']
        payload = _MAIN | {'after': 'c' * 40}
        trace = _push(client, source, payload=payload).raise_for_status().json()['trace_id']
        [historical] = _records(client)
        assert historical['status'] == 'unmatched'
        # 该业务标识对应下方将真正上报的独立 Push，不是历史事件或任意占位值。
        formal_id = 'push:83b3dedbf7e38b4735a0db5d5b817b273d066e32222abcc2185c541e9d69ca02'
        event = {'source_id': source, 'type': 'gitea.push', 'actor': 'alice', 'repository': 'lab/game',
                 'branch': 'main', 'event_id': formal_id, 'data': {'head_commit': {'message': '修复启动'}}}
        draft = [_rule(binding, id='exclude', conditions={'field': 'branch', 'op': 'eq', 'value': 'release'}),
                 _rule(binding, id='matched'), _rule(binding, id='stop', stop=True, template_id='event-summary'),
                 _rule(binding, id='later')]
        for data in ({'trace_id': trace}, {'event': event}):
            result = client.post(_SIMULATE, json={'rules': draft} | data).raise_for_status().json()
            assert [(r['rule_id'], r['status']) for r in result['results']] == [
                ('exclude', 'filtered'), ('matched', 'matched'), ('stop', 'stopped')]
            assert '条件不满足' in result['results'][0]['reason']
            assert '停止后续匹配' in result['results'][2]['reason']
            first, second = result['tasks']
            assert first['address'] == second['address'] == url
            assert first['message'] == 'alice 向 lab/game 的 main 分支推送了代码\n修复启动'
            assert second['message'] == 'gitea.push · alice · ***'
        for bad, status, detail in (
            ({}, 422, '请选择一个历史事件或粘贴事件 JSON'),
            ({'event': event, 'trace_id': trace}, 422, '请选择一个历史事件或粘贴事件 JSON'),
            ({'event': []}, 422, '请检查输入格式和长度'),
            ({'trace_id': 'unknown'}, 404, '历史事件不存在'),
            ({'event': event | {'source_id': 'unknown'}}, 422, '事件 JSON 中的事件源不存在'),
            ({'event': event, 'rules': [draft[0] | {'conditions': {'invalid': 'value'}}]},
             422, '[0].conditions：请填写 field、op、value 或逻辑组合'),
        ):
            response = client.post(_SIMULATE, json={'rules': draft} | bad)
            assert (response.status_code, response.json()['detail']) == (status, detail)
        assert _records(client) == [historical]
        assert (tmp_path / 'config/gateway.yaml').read_bytes() == config
        assert client.get('/api/admin/audit').json()[0]['action'] == 'rules.simulate'
        assert client.get(_RULES).raise_for_status().json() == []
        assert client.get(_DELIVERIES).raise_for_status().json() == []
        assert not received
        client.put(_RULES, json=[draft[1]]).raise_for_status()
        receipt = _push(client, source, payload=payload | {'after': 'd' * 40}).raise_for_status().json()
        assert not receipt['duplicate']
        # 列表不公开去重键；仍核对正式库按原业务标识登记，而不是用脱敏占位符去重。
        assert _records(client)[0]['event_id'] == '***'
        with closing(sqlite3.connect(tmp_path / 'data/gateway.sqlite3')) as db:
            assert db.execute('SELECT event_id FROM events WHERE trace_id=?', (receipt['trace_id'],)).fetchone() == (formal_id,)
        assert _wait_task(client, receipt['trace_id'], 'success')['message'] == first['message']
        assert len(received) == 1


def test_preview_sends_only_to_explicit_test_channel(serve, tmp_path):
    """规则和模板的真实测试消息只到显式实例，不能借正式地址或提交任意回调地址。"""
    with _receiver() as (formal, first), _receiver() as (test, second), serve() as client:
        _login(client, tmp_path)
        binding = _bind(client, formal)
        test_id = _create(client, test, name='测试专用', auth='bearer', token='fictional-test-token')
        trace = _push(client, binding['source_id'], payload=_MAIN).raise_for_status().json()['trace_id']
        original = _records(client)
        rule_form = {'rules': [_rule(binding)], 'trace_id': trace, 'task_index': 0}
        # 索引等于任务数；即使目标有效，也不能触发发送。
        out_of_range = client.post(_RULES + '/test', json=rule_form | {'task_index': 1, 'target_channel_id': test_id})
        assert (out_of_range.status_code, out_of_range.json()['detail']) == (422, '没有可测试的消息，请重新模拟')
        assert not first and not second
        template_form = {'draft': {'body': '调试 {{ actor }}', 'overrides': {'webhook': '测试副本 {{ branch }}'}},
                         'trace_id': trace}
        for endpoint, form, message, action in [
            (_RULES + '/test', rule_form, 'alice 向 lab/game 的 main 分支推送了代码\n修复启动', 'rules.test'),
            ('/api/admin/templates/test', template_form, '测试副本 main', 'templates.test'),
        ]:
            count = len(second)
            for bad in ({}, {'target_channel_id': ''}, {'target_channel_id': 'unknown'},
                        {'target_channel_id': test_id, 'address': formal}):
                assert client.post(endpoint, json=form | bad).status_code == 422
            assert not first and len(second) == count
            result = client.post(endpoint, json=form | {'target_channel_id': test_id}).raise_for_status().json()
            assert result['status'] == 'success' and result['http_status'] == 202
            assert not first and len(second) == count + 1
            _, headers, body = second[-1]
            assert headers['Authorization'] == 'Bearer fictional-test-token'
            assert body['message'] == message
            audit = client.get('/api/admin/audit').raise_for_status().json()[0]
            assert audit['action'] == action and audit['success']
        assert _records(client) == original
        assert client.get(_DELIVERIES).raise_for_status().json() == []
        records = client.get('/api/admin/channels/tests').raise_for_status()
        assert [row['channel_id'] for row in records.json()] == [test_id, test_id]
        assert 'fictional-test-token' not in records.text


def test_preview_editors_in_browser(serve, tmp_path):
    """核对显式测试目标，并验证草稿或事件变化会同时清除旧预览和流水线高亮。"""
    with _receiver() as (formal, first), _receiver() as (test, second), serve() as client, sync_playwright() as playwright:
        _login(client, tmp_path)
        binding = _bind(client, formal)
        target = _create(client, test, name='测试专用')
        trace = _push(client, binding['source_id'], payload=_MAIN).raise_for_status().json()['trace_id']
        original = _records(client)
        saved = _rule(binding, id='saved', enabled=False)
        client.put(_RULES, json=[saved]).raise_for_status()
        browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
        page = browser.new_page(viewport={'width': 390, 'height': 844})
        page.goto(str(client.base_url))
        page.get_by_label('管理员账号').fill(_ACCOUNT['username'])
        page.get_by_label('密码', exact=True).fill(_ACCOUNT['password'])
        page.get_by_role('button', name='登录', exact=True).click()
        page.get_by_role('link', name='通知规则').click()
        page.get_by_role('button', name='第 1 条规则设置：').click()
        page.get_by_label('规则标识').fill('unsaved')
        page.get_by_label('启用此规则').check()
        page.get_by_role('button', name='完成编辑').click()
        page.get_by_label('模拟数据').select_option(trace, timeout=4000)
        page.get_by_role('button', name='模拟规则').click()
        result = page.get_by_role('region', name='模拟结果')
        expect(result.get_by_text('unsaved：已匹配')).to_be_visible()
        expect(result.get_by_text(formal, exact=True)).to_be_visible()
        flow = page.get_by_role('region', name='规则流水线')
        highlights = flow.locator('[data-result]')
        expect(highlights).to_have_count(1)
        expect(highlights.first.get_by_text('已命中', exact=True)).to_be_visible()
        select = page.get_by_label('测试目标')
        send = page.get_by_role('button', name='测试发送', exact=True)
        expect(select).to_have_value('')
        expect(send).to_be_disabled()
        assert not first and not second
        select.select_option(target)
        send.click()
        expect(page.get_by_text('测试发送成功')).to_be_visible()
        assert not first and len(second) == 1 and '修复启动' in second[-1][2]['message']
        # 目标已选过，编辑后必须撤下旧结果，不能继续发送旧草稿。
        page.get_by_role('button', name='第 1 条规则设置：').click()
        page.get_by_label('规则标识').fill('edited-after-preview')
        page.get_by_role('button', name='完成编辑').click()
        expect(result).to_have_count(0)
        expect(highlights).to_have_count(0)
        expect(send).to_have_count(0)
        assert not first and len(second) == 1
        # 扣住请求，在响应前编辑同一条路由的条件，确保旧结果不能重新出现。
        pending = []
        page.route(f'**{_SIMULATE}', pending.append, times=1)
        simulate = page.get_by_role('button', name='模拟规则')
        simulate.click()
        expect(simulate).to_have_attribute('aria-busy', 'true')
        page.get_by_role('button', name='第 1 条规则设置：').click()
        page.get_by_label('组合条件（JSON）').fill('{"field":"branch","op":"eq","value":"main"}')
        page.get_by_role('button', name='完成编辑').click()
        with page.expect_response(lambda response: response.url.endswith(_SIMULATE)) as completed:
            pending[0].continue_()
        assert completed.value.json()['tasks']
        expect(simulate).to_be_enabled()
        expect(result).to_have_count(0)
        expect(highlights).to_have_count(0)
        expect(send).to_have_count(0)
        page.get_by_label('模拟数据').select_option('paste')
        expect(send).to_have_count(0)
        pasted = {key: original[0][key] for key in ('source_id', 'type', 'event_id', 'actor', 'repository', 'branch', 'data')}
        page.get_by_role('textbox', name='事件 JSON', exact=True).fill(json.dumps(pasted | {'actor': '虚构操作人'}))
        page.get_by_role('button', name='模拟规则').click()
        expect(result.get_by_text('虚构操作人 向 lab/game', exact=False)).to_be_visible()
        expect(select).to_have_value('')
        expect(highlights).to_have_count(1)
        page.get_by_label('模拟数据').select_option(trace)
        expect(highlights).to_have_count(0)
        expect(result).to_have_count(0)
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        assert client.get(_RULES).json() == [saved]
        page.get_by_role('link', name='消息模板').click()
        page.get_by_role('button', name='创建副本').click()
        page.get_by_label('通用正文', exact=True).fill('模板草稿 {{ actor }}')
        expect(page.get_by_text('模板草稿 alice', exact=True).first).to_be_visible()
        expect(select).to_have_value('')
        expect(send).to_be_disabled()
        select.select_option(target)
        send.click()
        expect(page.get_by_text('测试发送成功')).to_be_visible()
        assert not first and len(second) == 2 and second[-1][2]['message'] == '模板草稿 alice'
        assert _records(client) == original
        assert client.get(_DELIVERIES).json() == []
        browser.close()
