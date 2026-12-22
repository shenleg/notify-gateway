"""真实 Chromium 验证离线页面、首次接管、配置表单和后台审计。"""

import hashlib
import io
import json
import os
import re
from pathlib import Path
from zipfile import ZipFile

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


def test_workspace_keeps_hash_navigation_and_list_feedback(serve, tmp_path):
    """窄屏深链与返回保留当前位置；请求发出后先加载，再显示真实空列表。"""
    with serve() as client, sync_playwright() as playwright:
        account = {'username': 'operator', 'password': 'fictional-operator-only'}
        token = (tmp_path / 'credentials/bootstrap').read_text().strip()
        client.post('/api/setup', json=account | {'token': token}).raise_for_status()
        client.post('/api/login', json=account).raise_for_status()
        browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
        page = browser.new_page(viewport={'width': 390, 'height': 844})
        origin = str(client.base_url).rstrip('/')
        page.context.add_cookies([{'name': 'session', 'value': client.cookies['session'], 'url': origin}])
        pending = []
        page.route('**/api/admin/events?*', pending.append, times=1)
        page.goto(origin + '/#config')
        nav = page.get_by_role('navigation', name='后台导航')
        config = nav.get_by_role('link', name='配置管理')
        expect(config).to_have_attribute('aria-current', 'page')
        expect(config).to_be_in_viewport(ratio=1)
        nav.get_by_role('link', name='事件记录', exact=True).click()
        expect(page.get_by_text('正在加载事件记录…', exact=True)).to_be_visible()
        expect(page.get_by_text('暂无事件', exact=True)).to_have_count(0)
        pending[0].continue_()
        expect(page.get_by_text('暂无事件', exact=True)).to_be_visible()
        page.go_back()
        expect(page.get_by_role('heading', name='配置管理', exact=True)).to_be_visible()
        expect(config).to_be_in_viewport(ratio=1)
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        browser.close()


def test_admin_browses_and_downloads_matching_development_package(serve, tmp_path):
    """后台离线浏览发行指南并下载同版本白名单包；匿名不可访问，下载可追溯。"""
    with serve() as client, sync_playwright() as playwright:
        base = '/api/admin/development'
        assert client.get(base).status_code == 401
        assert client.get(base + '/package').status_code == 401
        account = {'username': 'developer', 'password': 'fictional-developer-only'}
        token = (tmp_path / 'credentials/bootstrap').read_text().strip()
        client.post('/api/setup', json=account | {'token': token}).raise_for_status()
        client.post('/api/login', json=account).raise_for_status()
        browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
        page = browser.new_page(viewport={'width': 390, 'height': 844})
        origin = str(client.base_url).rstrip('/')
        requested = []
        page.on('request', lambda request: requested.append(request.url))
        page.route('**/*', lambda route: route.continue_() if route.request.url.startswith(origin + '/')
                   else route.abort())
        page.goto(origin)
        page.get_by_label('管理员账号').fill(account['username'])
        page.get_by_label('密码', exact=True).fill(account['password'])
        page.get_by_role('button', name='登录', exact=True).click()
        page.get_by_role('link', name='开发指南').click(timeout=4000)
        expect(page.get_by_text('# 接入通用入站 Webhook', exact=False)).to_be_visible()
        page.get_by_role('button', name='离线开发与安装').click()
        expect(page.get_by_text('# 离线开发与安装', exact=False)).to_be_visible()
        page.get_by_role('button', name='契约测试').click()
        expect(page.get_by_text('--network none', exact=False)).to_be_visible()
        for title, heading in [('Jenkins 通知接入指南', '# 接入 Jenkins 通知'),
                               ('来源开发指南', '# 开发来源适配器'), ('领域术语', '# 内网消息通知网关'),
                               ('常见问题', '# 常见问题')]:
            page.get_by_role('button', name=title, exact=True).click()
            expect(page.get_by_text(heading, exact=False)).to_be_visible()
        with page.expect_download() as download:
            page.get_by_role('link', name='下载开发包').click()
        artifact = download.value
        content = artifact.path().read_bytes()
        with ZipFile(io.BytesIO(content)) as archive:
            manifest = json.loads(archive.read('release.json'))
            assert re.fullmatch(r'[0-9a-f]{64}', manifest['image_version'])
            assert manifest['api_version'] == 1
            assert artifact.suggested_filename == f"notify-gateway-sdk-{manifest['image_version']}.zip"
            expect(page.get_by_text(manifest['image_version'], exact=True)).to_be_visible()
            expect(page.get_by_text(hashlib.sha256(content).hexdigest(), exact=True)).to_be_visible()
            assert set(archive.namelist()) == {
                'release.json', 'README.md', 'AGENTS.md', 'docs/adapters/contract.md', 'requirements.txt',
                'gateway/adapter_sdk.py', 'gateway/adapter_contract.py', 'gateway/field_paths.py',
                'docs/adapters/inbound-webhook.md', 'docs/adapters/jenkins-notification.md',
                'docs/adapters/source-guide.md',
                'GLOSSARY.md', 'docs/adapters/faq.md',
                'examples/sources/build/adapter.py', 'examples/sources/build/manifest.json',
                'examples/sources/build/contract.json', 'examples/sources/build/sample.json',
                'examples/channels/robot/adapter.py', 'examples/channels/robot/manifest.json',
                'examples/channels/robot/contract.json',
                'templates/source/adapter.py', 'templates/source/manifest.json',
                'templates/channel/adapter.py', 'templates/channel/manifest.json',
            }
            assert '# 内网消息通知网关' in archive.read('GLOSSARY.md').decode()
            root = Path(__file__).resolve().parents[1]
            for name in ('requirements.txt', 'gateway/adapter_sdk.py', 'gateway/adapter_contract.py',
                         'gateway/field_paths.py', 'docs/adapters/contract.md',
                         'docs/adapters/inbound-webhook.md', 'docs/adapters/jenkins-notification.md',
                         'docs/adapters/source-guide.md', 'docs/adapters/faq.md'):
                assert archive.read(name) == (root / name).read_bytes()
            assert archive.read('GLOSSARY.md') == (root / 'docs/adapters/release/GLOSSARY.md').read_bytes()
        assert all(url.startswith(origin + '/') for url in requested)
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        assert any(row['path'] == base + '/package' and row['status'] == 200
                   for row in client.get('/api/admin/logs/access').raise_for_status().json())
        browser.close()
