"""通过真实后台验证纵向规则流水线、拖放和详情抽屉。"""

import os

from playwright.sync_api import expect, sync_playwright

from test_channels import _receiver
from test_delivery import _bind
from test_rules import _RULES, _rule
from test_sources import _login


def test_pipeline_scrolls_and_persists_drag_order_only_on_save(serve, tmp_path):
    """规则多时只滚动列表；重排和抽屉修改在显式保存前不改变生效规则。"""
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
        expect(page.get_by_role('button', name='保存路由规则')).to_be_in_viewport()
        rows.nth(0).get_by_title('拖动 pipeline-0 排序').drag_to(
            rows.nth(3).locator('.rule-node-card'), target_position={'x': 65, 'y': 35})
        expect(rows.nth(3).get_by_text('pipeline-0', exact=True)).to_be_visible()
        expect(rows.nth(0).get_by_text('pipeline-1', exact=True)).to_be_visible()
        rows.nth(3).get_by_text('pipeline-0', exact=True).dblclick()
        dialog = page.get_by_role('dialog', name='第 4 条规则设置')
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
        page.get_by_role('button', name='保存路由规则').click()
        expect(page.get_by_text('路由规则已保存', exact=True)).to_be_visible()
        expected = initial[1:4] + [initial[0] | {'stop': True}] + initial[4:]
        assert client.get(_RULES).raise_for_status().json() == expected
        page.reload()
        expect(rows.nth(3).get_by_text('pipeline-0', exact=True)).to_be_visible()
        page.set_viewport_size({'width': 390, 'height': 844})
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        assert flow.evaluate('el => el.scrollWidth <= el.clientWidth')
        browser.close()
