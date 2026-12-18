"""从管理入口、真实接收端和规则试算结果验证有序路由。"""

import os
import time

import yaml
from playwright.sync_api import expect, sync_playwright

from gateway.policy.rules import evaluate
from test_channels import _create as _channel, _receiver
from test_delivery import _DELIVERIES, _MAIN, _bind, _push_route, _wait_task
from test_sources import _ACCOUNT, _SECRET, _login, _push, _records

_RULES = '/api/admin/rules'


def _rule(binding, **changes):
    """按来源和渠道的 binding 与覆盖项返回规则样例；缺少实例标识抛出 KeyError。"""
    return {'id': 'team', 'enabled': True, 'source_id': binding['source_id'], 'event_type': 'gitea.push',
            'conditions': [], 'channel_ids': [binding['channel_id']], 'template_id': '', 'stop': False} | changes


def test_edit_ordered_rules(serve, tmp_path):
    """规则顺序和启停写入同一份 YAML，绑定错误不覆盖有效版本，不保存认证材料。"""
    with _receiver() as (url, received), serve() as client:
        assert client.get(_RULES).status_code == 401
        _login(client, tmp_path)
        assert client.get(_RULES).raise_for_status().json() == []
        binding = _bind(client, url)
        rules = [_rule(binding, id='ops', name='主分支通知', enabled=False), _rule(binding, name='主分支通知')]
        assert client.put(_RULES, json=rules).raise_for_status().json() == rules
        for change in [{'id': 'ops', 'name': '另一个名称'}, {'source_id': 'bad'}, {'event_type': ''}, {'channel_ids': []},
                       {'channel_ids': ['bad']}, {'token': 'secret'}, {'stop': 'true'}, {'name': '通' * 129},
                       {'template_id': 'missing-template'}, {'template_id': 'gitea-push', 'event_type': 'build.failed'}]:
            assert client.put(_RULES, json=[rules[0], rules[1] | change]).status_code == 422
        text = (tmp_path / 'config/gateway.yaml').read_text()
        assert client.get(_RULES).json() == yaml.safe_load(text)['rules'] == rules
        audit = client.get('/api/admin/audit').raise_for_status()
        assert audit.json()[0]['action'] == 'rules.update'
        for secret in (_SECRET, 'example-channel'):
            assert secret not in text + audit.text
        assert not received


def test_reject_invalid_condition_tree(serve, tmp_path):
    """保存前检查整棵条件树，短路分支也不能藏入非法正则或脚本。"""
    with _receiver() as (url, _), serve() as client:
        _login(client, tmp_path)
        binding = _bind(client, url)
        leaf = {'field': 'actor', 'op': 'eq', 'value': 'alice'}
        for invalid in [{'any': []}, {'not': []}, leaf | {'op': 'eval'}, leaf | {'field': 'data..user'},
                        leaf | {'op': 'in'}, leaf | {'op': 'regex', 'value': '[invalid-secret'},
                        leaf | {'token': 'invalid-secret'}]:
            rule = _rule(binding, conditions={'any': [leaf, invalid]})
            response = client.put(_RULES, json=[rule])
            assert response.status_code == 422 and 'invalid-secret' not in response.text
        assert client.get(_RULES).json() == []


def test_push_filters(serve, tmp_path):
    """排除机器人和跳过标记，区分事件未匹配与被过滤；未命中的 stop 不影响后续规则。"""
    with _receiver() as (url, received), serve() as client:
        _login(client, tmp_path)
        binding = _bind(client, url)
        filters = {'all': [{'field': 'repository', 'op': 'eq', 'value': 'lab/game'},
                           {'field': 'branch', 'op': 'in', 'value': ['main', 'release']},
                           {'not': {'any': [{'field': 'actor', 'op': 'regex', 'value': '-bot$'},
                                            {'field': 'data.head_commit.message', 'op': 'regex',
                                             'value': r'(?i)\[skip notify\]'}]}}]}
        routes = [_rule(binding, event_type='build.failed', stop=True),
                  _rule(binding, id='human', conditions=filters, stop=True)]
        client.put(_RULES, json=routes).raise_for_status()
        for suffix, change in [('c', {'sender': {'login': 'code-bot'}}),
                               ('d', {'head_commit': {'message': '测试 [SKIP notify]'}}),
                               ('e', {'ref': 'refs/heads/work'})]:
            _push(client, binding['source_id'], payload=_MAIN | change | {'after': suffix * 40}).raise_for_status()
            record = _records(client)[0]
            assert record['status'] == 'filtered' and '过滤' in record['reason'] and 'human' in record['reason']
            assert not client.get(_DELIVERIES).json() and not received
        _push(client, binding['source_id'], payload=_MAIN).raise_for_status()
        record = _records(client)[0]
        assert record['status'] == 'matched' and '停止' in record['reason']
        assert '事件类型不匹配' in record['reason']
        assert len(client.get(_DELIVERIES).json()) == 1


def test_generic_simulation():
    """非推送事件按嵌套业务字段计算计划，不改输入；停止后不再计算其他规则。"""
    event = {'source_id': 'ci', 'type': 'build.failed', 'actor': 'alice', 'event_id': 'build-42',
             'data': {'jobs': [{'failures': 3}], 'labels': ['release', 'ci']}}
    binding = {'source_id': 'ci', 'channel_id': 'one'}
    common = _rule(binding, event_type='build.failed', stop=True)
    config = {'channels': [{'id': key, 'url': 'https://example.org/', 'type': 'webhook', 'enabled': True}
                           for key in ('one', 'two')],
              'rules': [common | {'id': 'elsewhere', 'source_id': 'elsewhere'},
                        common | {'id': 'not_number', 'conditions': [{'field': 'actor', 'op': 'gte', 'value': 1}]},
                        common | {'channel_ids': ['one', 'two'], 'conditions': [
                            {'field': 'data.jobs.0.failures', 'op': 'gte', 'value': 3},
                            {'field': 'data.labels', 'op': 'contains', 'value': 'release'}]},
                        common | {'id': 'not_run'}]}
    before = yaml.safe_dump([event, config])
    plan = evaluate(event, config)
    assert [(r['rule_id'], r['status']) for r in plan['results']] == [
        ('elsewhere', 'unmatched'), ('not_number', 'filtered'), ('team', 'stopped')]
    assert [t['channel_id'] for t in plan['tasks']] == ['one', 'two']
    assert all(t['message'] and t['address'] == 'https://example.org/' for t in plan['tasks'])
    assert evaluate(event, config) == plan and yaml.safe_dump([event, config]) == before


def test_rendered_content_dedup(serve, tmp_path):
    """默认和显式推送模板正文相同应合并；同地址的第二种实际正文必须送达。"""
    with _receiver() as (url, received), serve() as client:
        _login(client, tmp_path)
        binding = _bind(client, url)
        routes = [_rule(binding), _rule(binding, id='explicit', template_id='gitea-push'),
                  _rule(binding, id='summary', template_id='event-summary')]
        client.put(_RULES, json=routes).raise_for_status()
        _push(client, binding['source_id'], payload=_MAIN).raise_for_status()
        [record] = _records(client)
        assert len(client.get(_DELIVERIES).json()) == 2
        deadline = time.monotonic() + 5  # 等待后台线程送出两条不同内容。
        while time.monotonic() < deadline and len(received) < 2:
            time.sleep(0.05)
        assert [r[2]['message'] for r in received] == [
            'alice 向 lab/game 的 main 分支推送了代码\n修复启动', f"gitea.push · alice · {record['event_id']}"]


def test_custom_templates_share_preview_and_dedup(serve, tmp_path):
    """同次推送保留不同预览正文；相同 Webhook 正文、不同邮件主题不重复发送。"""
    with _receiver() as (url, received), serve() as client:
        _login(client, tmp_path)
        binding = _bind(client, url)
        library = '/api/admin/templates'
        first = {'name': '研发', 'body': '共用正文', 'overrides': {'webhook': '推送：{{ actor }}'}, 'subject': '研发'}
        same = {'name': '副本', 'body': '推送：alice', 'subject': '不同邮件主题'}
        last = {'name': '运维', 'body': '分支：{{ branch }}'}
        broken = {'name': '缺字段', 'body': '{{ data.missing }}'}
        keys = [client.post(library, json=draft).raise_for_status().json()['id']
                for draft in (first, same, last, broken)]
        routes = [_push_route(binding | {'template_id': keys[0]})] + [
            _rule(binding, id=name, template_id=key) for name, key in zip(('same', 'broken', 'ops'), keys[1:])]
        client.put(_RULES, json=routes).raise_for_status()
        trace = _push(client, binding['source_id'], payload=_MAIN).raise_for_status().json()['trace_id']
        expected = [client.post(library + '/preview', json={
            'trace_id': trace, 'draft': {key: value for key, value in draft.items() if key != 'name'},
        }).raise_for_status().json()['messages']['webhook']['body'] for draft in (first, last)]
        deadline = time.monotonic() + 5  # 等待队列送达再比对实收内容。
        while time.monotonic() < deadline and len(received) < 2:
            time.sleep(0.05)
        assert [body['message'] for _, _, body in received] == expected == ['推送：alice', '分支：main']
        assert len(client.get(_DELIVERIES, params={'trace_id': trace}).raise_for_status().json()) == 2
        [event] = _records(client)
        assert 'same：已匹配' in event['reason'] and '重复通知已合并' in event['reason']
        assert '缺失字段 data.missing' in event['reason']


def test_mail_subject_dedup():
    """路由试算保留同地址同正文但主题不同的邮件，并合并正文和主题都相同的副本。"""
    event = {'source_id': 'ci', 'type': 'build.failed', 'actor': 'alice'}
    binding = {'source_id': 'ci', 'channel_id': 'mail'}
    drafts = [dict(id='first', body='构建失败', subject='{{ actor }}'),
              dict(id='copy', body='构建失败', subject='alice'),
              dict(id='different', body='构建失败', subject='请处理')]
    config = {'templates': drafts,
              'channels': [{'id': 'mail', 'url': 'team@example.test', 'type': 'smtp', 'enabled': True}],
              'rules': [_rule(binding, id=draft['id'], template_id=draft['id'], event_type='build.failed')
                        for draft in drafts]}
    assert [(task['rule_id'], task['message'], task['subject']) for task in evaluate(event, config)['tasks']] == [
        ('first', '构建失败', 'alice'), ('different', '构建失败', '请处理')]


def test_actual_requests_per_channel(serve, tmp_path):
    """多条路由共享去重范围；另一实例独立成功，不替失败渠道重发。"""
    with _receiver(400) as (dev, rejected), _receiver() as (ops, received), serve() as client:
        _login(client, tmp_path)
        binding = _bind(client, dev)
        second = _channel(client, ops)
        routes = [_push_route(binding), _rule(binding), _rule(binding, id='both', channel_ids=[binding['channel_id'], second]),
                  _rule(binding, id='stop', channel_ids=[second], stop=True),
                  _rule(binding, id='later', template_id='event-summary')]
        client.put(_RULES, json=routes).raise_for_status()
        trace = _push(client, binding['source_id'], payload=_MAIN).raise_for_status().json()['trace_id']
        [event] = _records(client)
        assert event['status'] == 'matched' and '停止' in event['reason'] and '重复' in event['reason']
        deadline = time.monotonic() + 5  # 等待两个异步请求均完成。
        while time.monotonic() < deadline:
            tasks = client.get(_DELIVERIES, params={'trace_id': trace}).raise_for_status().json()
            if len(tasks) == 2 and all(t['status'] in ('permanent', 'success') for t in tasks):
                break
            time.sleep(0.05)
        assert [(t['channel_id'], t['address'], t['status']) for t in tasks] == [
            (binding['channel_id'], dev, 'permanent'), (second, ops, 'success')]
        assert len(received) == len(rejected) == 1
        for task, (_, _, body) in zip(tasks, rejected + received):
            assert body['message'] == task['message'] == 'alice 向 lab/game 的 main 分支推送了代码\n修复启动'
            assert body['delivery_id'] == task['delivery_id']


def test_ordered_rules_form(serve, tmp_path):
    """现场添加组合条件及双渠道，把新规则移到前面后保存、刷新并核对 YAML。"""
    with _receiver() as (dev, _), _receiver() as (ops, _), serve() as client, sync_playwright() as playwright:
        _login(client, tmp_path)
        binding = _bind(client, dev)
        second = _channel(client, ops, name='运维接收端')
        fallback = _rule(binding, id='fallback', template_id='event-summary')
        client.put(_RULES, json=[fallback]).raise_for_status()
        browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
        page = browser.new_page(viewport={'width': 390, 'height': 844})
        page.goto(str(client.base_url))
        page.get_by_label('管理员账号').fill(_ACCOUNT['username'])
        page.get_by_label('密码', exact=True).fill(_ACCOUNT['password'])
        page.get_by_role('button', name='登录', exact=True).click()
        page.get_by_role('link', name='通知规则').click(timeout=4000)
        page.get_by_role('button', name='添加路由规则').click(timeout=4000)
        new_rule = page.get_by_role('group', name='第 2 条规则')
        new_rule.get_by_label('规则标识').fill('release')
        new_rule.get_by_label('规则来源').select_option(binding['source_id'])
        new_rule.get_by_label('事件类型', exact=True).fill('gitea.push')
        condition = {'not': {'field': 'actor', 'op': 'regex', 'value': '-bot$'}}
        new_rule.get_by_label('组合条件（JSON）').fill(yaml.safe_dump(condition))
        new_rule.get_by_role('checkbox', name='运维接收端').check()
        new_rule.get_by_role('checkbox', name='研发', exact=True).check()
        new_rule.get_by_label('启用此规则').check()
        new_rule.get_by_label('匹配后停止').check()
        page.get_by_role('button', name='完成编辑').click()
        page.get_by_role('button', name='上移 release').click()
        page.get_by_role('button', name='保存所有规则').click()
        expect(page.get_by_role('alert')).to_contain_text('第 1 条规则')
        assert client.get(_RULES).json() == [fallback]
        page.get_by_role('button', name='第 1 条规则设置：').click()
        first = page.get_by_role('group', name='第 1 条规则')
        first.get_by_label('组合条件（JSON）').fill('{"not":{"field":"actor","op":"regex","value":"-bot$"}}')
        page.get_by_role('button', name='完成编辑').click()
        page.get_by_role('button', name='保存所有规则').click()
        expect(page.get_by_role('status').get_by_text('路由规则已保存')).to_be_visible()
        expected = [_rule(binding, id='release', conditions=condition,
                          channel_ids=[second, binding['channel_id']], stop=True), fallback]
        config = (tmp_path / 'config/gateway.yaml').read_text()
        assert client.get(_RULES).json() == yaml.safe_load(config)['rules'] == expected
        assert _SECRET not in config and 'example-channel' not in config
        page.reload()
        page.get_by_role('button', name='第 1 条规则设置：').click()
        expect(first.get_by_label('规则标识')).to_have_value('release')
        expect(first.get_by_label('匹配后停止')).to_be_checked()
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        browser.close()


def test_rule_results_in_browser(serve, tmp_path):
    """展开事件详情可区分未匹配、被过滤、匹配后停止，且停止后的规则没有执行。"""
    with _receiver() as (url, received), serve() as client, sync_playwright() as playwright:
        _login(client, tmp_path)
        binding = _bind(client, url)
        source_id = binding['source_id']
        _push(client, source_id, payload=_MAIN | {'after': 'c' * 40}).raise_for_status()
        _records(client)
        filter_ = {'field': 'actor', 'op': 'ne', 'value': 'release-bot'}
        routes = [_rule(binding, id='team', conditions=filter_, stop=True),
                  _rule(binding, id='later', enabled=False)]
        client.put(_RULES, json=routes).raise_for_status()
        bot = _MAIN | {'after': 'd' * 40, 'sender': {'login': 'release-bot'}}
        _push(client, source_id, payload=bot).raise_for_status()
        _records(client)
        client.put(_RULES, json=[routes[0], routes[1] | {'enabled': True}]).raise_for_status()
        trace = _push(client, source_id, payload=_MAIN).raise_for_status().json()['trace_id']
        _wait_task(client, trace, 'success')
        assert len(received) == 1

        browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
        page = browser.new_page(viewport={'width': 390, 'height': 844})
        page.goto(str(client.base_url))
        page.get_by_label('管理员账号').fill(_ACCOUNT['username'])
        page.get_by_label('密码', exact=True).fill(_ACCOUNT['password'])
        page.get_by_role('button', name='登录', exact=True).click()
        page.get_by_role('link', name='事件记录').click(timeout=4000)
        entries = page.get_by_role('region', name='最近接收').locator('tbody tr')
        detail = page.get_by_role('complementary', name='事件详情')
        expect(entries).to_have_count(3)
        expect(entries.nth(2).get_by_text('未匹配', exact=True)).to_be_visible()
        filtered = entries.nth(1)
        expect(filtered.get_by_text('已过滤', exact=True)).to_be_visible()
        filtered.get_by_role('button', name='查看详情：').click()
        expect(detail.get_by_role('list', name='规则处理结果')).to_contain_text('team · 已过滤')
        matched = entries.nth(0)
        matched.get_by_role('button', name='查看详情：').click()
        result = detail.get_by_role('list', name='规则处理结果')
        expect(result).to_contain_text('team · 匹配后停止')
        expect(result).not_to_contain_text('later')
        expect(detail.get_by_text(trace, exact=True)).to_be_visible()
        browser.close()
