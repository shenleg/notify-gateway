"""通过真实后台验证按事件源切换、纵向流水线和跨来源草稿。"""

import os

from playwright.sync_api import expect, sync_playwright

from test_channels import _receiver
from test_delivery import _bind
from test_rules import _RULES, _rule
from test_sources import _create, _login, _push


def test_pipeline_scrolls_and_persists_drag_order_only_on_save(serve, tmp_path):
    """长列表独立滚动；抽屉标明必填字段，草稿改动仅在显式保存后生效。"""
    with _receiver() as (url, _), serve() as client, sync_playwright() as playwright:
        _login(client, tmp_path)
        binding = _bind(client, url)
        initial = [_rule(binding, id=f'pipeline-{i}', enabled=i != 2, stop=i == 1) for i in range(30)]
        client.put(_RULES, json=initial).raise_for_status()
        browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
        page = browser.new_page(viewport={'width': 1280, 'height': 800})
        origin = str(client.base_url).rstrip('/')
        page.context.add_cookies([{'name': 'session', 'value': client.cookies['session'], 'url': origin}])
        page.goto(origin + '/#rules')
        flow = page.get_by_role('region', name='规则流水线')
        rows = flow.get_by_role('listitem')
        expect(rows).to_have_count(30)
        assert flow.evaluate('el => el.scrollHeight > 2 * el.clientHeight')
        expect(rows.nth(0).get_by_text('已启用', exact=True)).to_be_visible()
        expect(rows.nth(1).get_by_text('匹配后停止', exact=True)).to_be_visible()
        expect(rows.nth(2).get_by_text('已停用', exact=True)).to_be_visible()
        expect(page.get_by_role('button', name='保存所有规则')).to_be_in_viewport()
        rows.nth(0).get_by_title('拖动 pipeline-0 排序').drag_to(
            rows.nth(3).locator('.rule-node-card'), target_position={'x': 65, 'y': 35})
        expect(rows.nth(3).get_by_text('pipeline-0', exact=True)).to_be_visible()
        expect(rows.nth(0).get_by_text('pipeline-1', exact=True)).to_be_visible()
        rows.nth(3).get_by_text('pipeline-0', exact=True).dblclick()
        dialog = page.get_by_role('dialog', name='第 4 条规则设置')
        for label in ('规则标识', '事件类型'):
            expect(dialog.get_by_role('textbox', name=label, exact=True)).to_have_attribute('required', '')
            expect(dialog.get_by_text(f'{label} 必填', exact=True)).to_be_visible()
        expect(dialog.get_by_label('规则标识')).to_have_value('pipeline-0')
        targets = dialog.get_by_role('group', name='通知目标')
        expect(targets.get_by_text(url, exact=True)).to_be_visible()
        expect(targets.get_by_role('button', name='添加固定人员')).to_have_count(0)
        channel = dialog.get_by_role('checkbox', name='研发', exact=True)
        channel.uncheck()
        expect(targets.get_by_text('先选择投递渠道，再查看或配置通知目标。')).to_be_visible()
        expect(targets.get_by_text(url, exact=True)).to_have_count(0)
        channel.check()
        expect(targets.get_by_text(url, exact=True)).to_be_visible()
        dialog.get_by_label('匹配后停止').check()
        page.keyboard.press('Escape')
        expect(dialog).to_have_count(0)
        expect(rows.nth(3).get_by_role('button', name='第 4 条规则设置：pipeline-0')).to_be_focused()
        expect(rows.nth(3).get_by_text('匹配后停止', exact=True)).to_be_visible()
        assert client.get(_RULES).raise_for_status().json() == initial
        page.get_by_role('button', name='保存所有规则').click()
        expect(page.get_by_text('路由规则已保存', exact=True)).to_be_visible()
        expected = initial[1:4] + [initial[0] | {'stop': True}] + initial[4:]
        assert client.get(_RULES).raise_for_status().json() == expected
        page.reload()
        expect(rows.nth(3).get_by_text('pipeline-0', exact=True)).to_be_visible()
        page.set_viewport_size({'width': 390, 'height': 844})
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        assert flow.evaluate('el => el.scrollWidth <= el.clientWidth')
        browser.close()


def test_switch_sources_keeps_drafts_and_scopes_sorting_and_simulation(serve, tmp_path):
    """交错存储的来源各自排序、模拟和编辑，切换不丢草稿且统一保存。"""
    with _receiver() as (url, _), serve() as client, sync_playwright() as playwright:
        _login(client, tmp_path)
        binding = _bind(client, url)
        first = binding['source_id']
        second = _create(client, '测试事件源')
        empty = _create(client, '联调事件源')
        first_trace = _push(client, first).raise_for_status().json()['trace_id']
        second_trace = _push(client, second).raise_for_status().json()['trace_id']
        initial = [_rule(binding, id='first'), _rule(binding, id='other', source_id=second),
                   _rule(binding, id='last', stop=True)]
        client.put(_RULES, json=initial).raise_for_status()
        browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
        page = browser.new_page(viewport={'width': 390, 'height': 844})
        origin = str(client.base_url).rstrip('/')
        page.context.add_cookies([{'name': 'session', 'value': client.cookies['session'], 'url': origin}])
        page.goto(origin + '/#rules')
        source = page.get_by_role('combobox', name='事件源', exact=True)
        rows = page.get_by_role('region', name='规则流水线').get_by_role('listitem')
        sample = page.get_by_label('模拟数据')
        expect(source).to_have_value(first)
        expect(rows).to_have_count(2)
        expect(page.get_by_role('option', name='研发（2 条）')).to_have_attribute('value', first)
        sample.select_option(first_trace)
        expect(sample.locator(f'option[value="{second_trace}"]')).to_have_count(0)
        page.get_by_role('button', name='上移 last').click()
        page.get_by_role('button', name='模拟规则').click()
        results = page.get_by_role('region', name='模拟结果')
        expect(results).to_contain_text('last：已匹配，停止后续匹配')
        expect(results).not_to_contain_text('other')
        expect(results).not_to_contain_text('first')
        expect(rows.nth(0)).to_have_attribute('data-result', 'stopped')
        expect(rows.nth(0).get_by_text('命中并停止', exact=True)).to_be_visible()
        expect(rows.nth(1).get_by_text('未执行', exact=True)).to_be_visible()
        source.select_option(second)
        expect(results).to_have_count(0)
        expect(rows).to_have_count(1)
        expect(rows.first.get_by_text('已启用', exact=True)).to_be_visible()
        expect(rows.first).to_contain_text('other')
        sample.select_option(second_trace)
        expect(sample.locator(f'option[value="{first_trace}"]')).to_have_count(0)
        page.get_by_role('button', name='第 1 条规则设置：other').click()
        page.get_by_label('组合条件（JSON）').fill('{')
        page.get_by_role('button', name='完成编辑').click()
        source.select_option(empty)
        expect(page.get_by_text('此事件源暂无路由规则。', exact=False)).to_be_visible()
        expect(page.get_by_text('此事件源暂无历史事件', exact=False)).to_be_visible()
        source.select_option(first)
        expect(rows.first).to_contain_text('last')
        expect(page.get_by_text('2 个事件源有未保存修改')).to_be_visible()
        save = page.get_by_role('button', name='保存所有规则')
        save.click()
        expect(page.get_by_role('alert')).to_contain_text('测试事件源 · 第 1 条规则：组合条件不是有效的 JSON')
        assert client.get(_RULES).raise_for_status().json() == initial
        page.get_by_role('button', name='定位规则').click()
        expect(page.get_by_role('dialog')).to_be_visible()
        expect(page.get_by_label('规则来源')).to_have_value(second)
        condition = '{"field":"branch","op":"eq","value":"main"}'
        page.get_by_label('组合条件（JSON）').fill(condition)
        page.get_by_role('button', name='完成编辑').click()
        expect(source).to_have_value(second)
        save.click()
        expect(page.get_by_text('路由规则已保存', exact=True)).to_be_visible()
        assert client.get(_RULES).raise_for_status().json() == [initial[2], initial[1] | {
            'conditions': {'field': 'branch', 'op': 'eq', 'value': 'main'},
        }, initial[0]]
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        browser.close()


def test_duplicate_rule_ids_are_reported_in_drafts_before_saving(serve, tmp_path):
    """跨来源的停用规则也占用标识；抽屉即时提示，整表保存不提交重名草稿。"""
    with _receiver() as (url, _), serve() as client, sync_playwright() as playwright:
        _login(client, tmp_path)
        binding = _bind(client, url)
        second = _create(client, '测试事件源')
        initial = [_rule(binding, id='主分支推送', enabled=False), _rule(binding, id='测试-主分支推送', source_id=second)]
        client.put(_RULES, json=initial).raise_for_status()
        browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
        page = browser.new_page()
        origin = str(client.base_url).rstrip('/')
        page.context.add_cookies([{'name': 'session', 'value': client.cookies['session'], 'url': origin}])
        page.goto(origin + '/#rules')
        page.get_by_role('combobox', name='事件源', exact=True).select_option(second)
        page.get_by_role('button', name='第 1 条规则设置：测试-主分支推送').click()
        dialog = page.get_by_role('dialog')
        identifier = dialog.get_by_role('textbox', name='规则标识', exact=True)
        identifier.fill('主分支推送')
        expect(identifier).to_have_attribute('aria-invalid', 'true')
        expect(dialog.get_by_role('alert')).to_contain_text('规则标识重复')
        dialog.get_by_role('button', name='完成编辑').click()
        save = page.get_by_role('button', name='保存所有规则')
        put_requests = []
        page.on('request', lambda request: put_requests.append(request.url) if request.method == 'PUT' else None)
        save.click()
        expect(page.get_by_role('alert')).to_contain_text('测试事件源 · 第 1 条规则：规则标识重复')
        assert client.get(_RULES).raise_for_status().json() == initial
        page.get_by_role('button', name='定位规则').click()
        expect(identifier).to_have_value('主分支推送')
        identifier.fill('测试-推送通知')
        expect(dialog.get_by_role('alert')).to_have_count(0)
        dialog.get_by_role('button', name='完成编辑').click()
        save.click()
        expect(page.get_by_text('路由规则已保存', exact=True)).to_be_visible()
        assert put_requests == [origin + _RULES]
        assert client.get(_RULES).raise_for_status().json() == [initial[0], initial[1] | {'id': '测试-推送通知'}]
        browser.close()


def test_rule_names_can_repeat_without_changing_rule_identity(serve, tmp_path):
    """重名卡片仍按标识关联模拟结果；名称刷新后保留，清空后回退到标识。"""
    with _receiver() as (url, _), serve() as client, sync_playwright() as playwright:
        _login(client, tmp_path)
        binding = _bind(client, url)
        trace = _push(client, binding['source_id']).raise_for_status().json()['trace_id']
        name = '推送通知（研发）'
        initial = [_rule(binding, id='first', name=name), _rule(binding, id='second', conditions={
            'field': 'branch', 'op': 'eq', 'value': 'other-branch',
        })]
        client.put(_RULES, json=initial).raise_for_status()
        browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
        page = browser.new_page(viewport={'width': 390, 'height': 844})
        origin = str(client.base_url).rstrip('/')
        page.context.add_cookies([{'name': 'session', 'value': client.cookies['session'], 'url': origin}])
        page.goto(origin + '/#rules')
        flow = page.get_by_role('region', name='规则流水线')
        rows = flow.get_by_role('listitem')
        page.get_by_role('button', name='第 2 条规则设置：second').click()
        dialog = page.get_by_role('dialog')
        rule_name = dialog.get_by_role('textbox', name='规则名称', exact=True)
        rule_name.fill(name)
        expect(dialog.get_by_label('规则标识')).to_have_value('second')
        dialog.get_by_role('button', name='完成编辑').click()
        save = page.get_by_role('button', name='保存所有规则')
        saved = page.get_by_text('路由规则已保存', exact=True)
        save.click()
        expect(saved).to_be_visible()
        assert client.get(_RULES).raise_for_status().json() == [initial[0], initial[1] | {'name': name}]
        page.reload()
        expect(flow.get_by_text(name, exact=True)).to_have_count(2)
        page.get_by_label('模拟数据').select_option(trace)
        page.get_by_role('button', name='模拟规则').click()
        expect(rows.nth(0)).to_have_attribute('data-result', 'matched')
        expect(rows.nth(1)).to_have_attribute('data-result', 'filtered')
        page.get_by_role('button', name=f'第 2 条规则设置：{name}').click()
        expect(rule_name).to_have_value(name)
        rule_name.fill('')
        dialog.get_by_role('button', name='完成编辑').click()
        expect(rows.nth(1).get_by_text('second', exact=True)).to_be_visible()
        save.click()
        expect(saved).to_be_visible()
        assert client.get(_RULES).raise_for_status().json() == initial
        browser.close()
