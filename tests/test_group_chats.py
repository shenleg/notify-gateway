"""从浏览器验证群聊通讯录的列表、单条编辑与生效边界。"""

import os

from playwright.sync_api import expect, sync_playwright

from test_sources import _login

_GROUPS = '/api/admin/group-chats'


def test_group_chat_directory_edits_one_entry_at_a_time(serve, tmp_path):
    """列表不展示输入框；取消不生效，失败保留草稿，保存只更新所选映射。"""
    with serve() as client, sync_playwright() as playwright:
        _login(client, tmp_path)
        initial = [{'alias': '研发', 'group_id': 'dev-id'}, {'alias': '运维', 'group_id': 'ops-id'}]
        client.put(_GROUPS, json=initial).raise_for_status()
        browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
        page = browser.new_page(viewport={'width': 390, 'height': 844})
        origin = str(client.base_url).rstrip('/')
        page.context.add_cookies([{'name': 'session', 'value': client.cookies['session'], 'url': origin}])
        page.goto(origin + '/#group-chats')
        dev = page.get_by_role('article', name='研发', exact=True)
        group_id = page.get_by_label('原始群聊 ID', exact=True)
        alias = page.get_by_label('群聊别名', exact=True)
        expect(dev).to_contain_text('dev-id')
        expect(group_id).to_have_count(0)
        dev.get_by_role('button', name='编辑').click()
        expect(group_id).to_have_value('dev-id')
        group_id.fill('unsaved-id')
        page.get_by_role('button', name='取消', exact=True).click()
        expect(dev).to_contain_text('dev-id')
        assert client.get(_GROUPS).raise_for_status().json() == initial
        dev.get_by_role('button', name='编辑').click()
        alias.fill('运维')
        group_id.fill('new-dev-id')
        save = page.get_by_role('button', name='保存通讯录')
        save.click()
        expect(page.get_by_role('alert')).to_contain_text('群聊别名重复')
        expect(group_id).to_have_value('new-dev-id')
        assert client.get(_GROUPS).raise_for_status().json() == initial
        alias.fill('研发通知')
        save.click()
        renamed = page.get_by_role('article', name='研发通知', exact=True)
        expect(renamed).to_contain_text('new-dev-id')
        expect(dev).to_have_count(0)
        expect(group_id).to_have_count(0)
        assert client.get(_GROUPS).raise_for_status().json() == [
            {'alias': '研发通知', 'group_id': 'new-dev-id'}, initial[1],
        ]
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        browser.close()


def test_group_chat_removal_requires_confirmation(serve, tmp_path):
    """移除映射前提示别名引用的影响，取消确认保留原条目。"""
    with serve() as client, sync_playwright() as playwright:
        _login(client, tmp_path)
        initial = [{'alias': '研发', 'group_id': 'dev-id'}, {'alias': '运维', 'group_id': 'ops-id'}]
        client.put(_GROUPS, json=initial).raise_for_status()
        browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
        page = browser.new_page()
        origin = str(client.base_url).rstrip('/')
        page.context.add_cookies([{'name': 'session', 'value': client.cookies['session'], 'url': origin}])
        page.goto(origin + '/#group-chats')
        dev = page.get_by_role('article', name='研发', exact=True)
        dev.get_by_role('button', name='编辑').click()
        remove = page.get_by_role('button', name='移除映射')
        dialog = page.get_by_role('alertdialog', name='移除群聊映射？')
        remove.click()
        expect(dialog).to_contain_text('引用「研发」的通知规则')
        dialog.get_by_role('button', name='取消').click()
        expect(dialog).to_have_count(0)
        assert client.get(_GROUPS).raise_for_status().json() == initial
        remove.click()
        dialog.get_by_role('button', name='确认移除').click()
        expect(page.get_by_text('已移除群聊映射', exact=True)).to_be_visible()
        expect(dev).to_have_count(0)
        expect(page.get_by_role('article', name='运维', exact=True)).to_contain_text('ops-id')
        assert client.get(_GROUPS).raise_for_status().json() == [initial[1]]
        browser.close()
