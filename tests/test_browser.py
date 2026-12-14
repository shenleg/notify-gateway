"""真实 Chromium 验证离线页面、首次接管、配置表单和后台审计。"""

import os

import yaml
from playwright.sync_api import expect, sync_playwright


def test_wizard_and_login(serve, tmp_path):
    """只允许同源资源；跳过事件源与渠道后能重登、编辑名称并核对宿主文件。"""
    with serve() as client, sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
        page = browser.new_page(viewport={'width': 390, 'height': 844})
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.on('requestfailed', lambda request: errors.append(request.url))
        page.on('response', lambda response: errors.append(response.url) if not response.ok else None)
        origin = str(client.base_url).rstrip('/')
        page.route('**/*', lambda route: route.continue_() if route.request.url.startswith(origin + '/')
                   else route.abort())
        page.goto(origin)
        token = (tmp_path / 'credentials/bootstrap').read_text().strip()
        page.get_by_label('初始化凭据').fill(token, timeout=4000)
        page.get_by_label('管理员账号').fill('alice')
        password = 'fictional-sample-only'
        page.get_by_label('密码', exact=True).fill(password)
        page.get_by_label('确认密码').fill(password)
        page.get_by_role('button', name='创建管理员').click()
        page.get_by_role('button', name='跳过事件源与投递渠道设置').click()
        expect(page.get_by_text('初始化网关', exact=True)).to_be_visible()
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        page.get_by_label('网关名称').fill('示例研发网关')
        page.get_by_role('button', name='保存名称').click()
        expect(page.get_by_text('修改网关名称', exact=True)).to_be_visible()
        assert yaml.safe_load((tmp_path / 'config/gateway.yaml').read_text()) == {
            'gateway_name': '示例研发网关', 'sources': [], 'channels': []}
        page.get_by_role('button', name='退出登录').click()
        page.set_viewport_size({'width': 1280, 'height': 800})
        page.get_by_label('管理员账号').fill('alice')
        page.get_by_label('密码', exact=True).fill(password)
        page.get_by_role('button', name='登录', exact=True).click()
        expect(page.get_by_label('网关名称')).to_have_value('示例研发网关')
        assert password not in page.content() and token not in page.content()
        assert not errors
        browser.close()
