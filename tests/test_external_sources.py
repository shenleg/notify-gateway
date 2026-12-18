"""在独立契约及真实网关入口验证外置来源，样例和密钥均为虚构。"""

import hmac
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from playwright.sync_api import expect, sync_playwright

from test_sources import _ACCOUNT, _EVENTS, _SOURCES, _create, _login, _push, _records

_CATALOG = _SOURCES + '/adapters'
_SAMPLE = Path('examples/sources/build')


def test_standalone_source(tmp_path):
    """只提供公开接口和来源工程，验证验签及映射不依赖网关源码或 Web 框架。"""
    # 新进程不继承测试运行器的项目搜索路径，也不提供 gateway 的其余模块。
    sdk = tmp_path / 'gateway/adapter_sdk.py'
    sdk.parent.mkdir()
    sdk.write_bytes(Path('gateway/adapter_sdk.py').read_bytes())
    subprocess.run([sys.executable, '-I', '-c', '''
import hmac, importlib.util, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from gateway.adapter_sdk import SourceRequest, SourceManifest, discover
assert importlib.util.find_spec('gateway.app') is None
sources, errors = discover(Path(sys.argv[2]), SourceManifest, 'parse', {'gitea'})
assert not errors, errors
source = sources['build']
body = (Path(sys.argv[2]) / 'build/sample.json').read_bytes()
headers = {}
request = SourceRequest(headers, body, {'site': 'qa', 'signing': 'example'})
try:
    source.handler(request)
except PermissionError:
    pass
else:
    raise AssertionError('未验签')
headers['x-build-signature'] = hmac.digest(b'example', body, 'sha256').hex()
event = source.handler(request)
assert event.event_id == 'change-42' and event.type == 'build.failed'
assert event.actor == 'alice' and event.data['build']['owner'] == 'bob'
assert event.data['site'] == 'qa'
''', str(tmp_path), str(_SAMPLE.parent.resolve())], check=True)


@pytest.fixture
def install(tmp_path, monkeypatch):
    """把当前测试的网关指向独立挂载点，返回安装样例的函数；文件错误透传。"""
    root = tmp_path / 'extensions'
    monkeypatch.setenv('GATEWAY_ADAPTERS', str(root))

    def place(name='build', *, code=None, **overrides):
        """在 name 目录写入覆盖清单和可选的入口代码，返回目录；写入失败透传。"""
        directory = root / 'sources' / name
        directory.mkdir(parents=True)
        manifest = json.loads((_SAMPLE / 'manifest.json').read_bytes()) | overrides
        (directory / 'manifest.json').write_text(json.dumps(manifest))
        (directory / 'adapter.py').write_text(code or (_SAMPLE / 'adapter.py').read_text())
        return directory

    return place


def test_restart_discovery_and_faults(serve, tmp_path, install):
    """只在重启发现；隔离同名、依赖、版本、入口和表单故障，内置实例仍可工作。"""
    with serve() as client:
        assert client.get(_CATALOG).status_code == 401
        _login(client, tmp_path)
        one = _create(client)
        install()
        assert not client.get(_CATALOG).raise_for_status().json()['adapters']
    install('conflict', id='gitea', code='raise SystemExit()')
    install('old', id='old', api_version=99)
    install('missing', id='missing', requires=['absent_package_31'])
    install('bad', id='bad', code="raise RuntimeError('private-value')")
    install('wrong', id='wrong', code='def parse(a, b): pass')
    install('invalid', id='invalid', settings={'leak': {'label': '标记', 'sensitive': 'false'}})
    install('copy_a', id='copy')
    install('copy_b', id='copy')
    with serve() as client:
        client.post('/api/login', json=_ACCOUNT).raise_for_status()
        catalog = client.get(_CATALOG).raise_for_status().json()
        [adapter] = catalog['adapters']
        assert adapter['id'] == 'build' and adapter['version'] == '1.0.0'
        assert adapter['settings']['signing']['sensitive']
        assert len(client.get(_SOURCES).json()) == 1
        errors = catalog['errors']
        assert '内置' in errors['conflict'] and '版本' in errors['old']
        assert 'absent_package_31' in errors['missing'] and '加载' in errors['bad']
        assert '入口' in errors['wrong'] and '清单' in errors['invalid']
        assert '重复' in errors['copy_a'] and '重复' in errors['copy_b']
        system = client.get('/api/admin/logs/system').text
        assert all(name in system for name in errors)
        assert 'private-value' not in str(errors) + system
        _push(client, one).raise_for_status()
        assert _records(client)[0]['type'] == 'gitea.push'



_KEY = 'fictional-external-source-only'
_NEW = {'type': 'build', 'name': '研发构建', 'settings': {'site': 'qa', 'signing': _KEY}}


def test_configured_source_failure_is_local(serve, tmp_path, install):
    """原实例失载仅阻塞其接入，保留原配置，拒绝复制为未经校验的新实例。"""
    adapter = install()
    with serve() as client:
        _login(client, tmp_path)
        builtin = _create(client)
        source = client.post(_SOURCES, json=_NEW | {'enabled': True}).raise_for_status().json()['id']
    (adapter / 'adapter.py').write_text("raise RuntimeError('private-fault')")
    with serve() as client:
        client.post('/api/login', json=_ACCOUNT).raise_for_status()
        assert client.get('/health/ready').raise_for_status().json()['config'] == 'ok'
        assert _report(client, source).status_code == 503
        _push(client, builtin).raise_for_status()
        _create(client, name='其他来源')
        config = client.get('/api/admin/config').raise_for_status().json()
        values = yaml.safe_load(config['yaml'])
        [saved] = [item for item in values['sources'] if item['id'] == source]
        values['sources'].append(saved | {'id': 'unverified-copy'})
        assert client.put('/api/admin/config', json={'version': config['version'],
                          'yaml': yaml.safe_dump(values)}).status_code == 422


def test_external_settings(serve, tmp_path, install):
    """按清单校验设置；轮换后可单独查看凭据，但列表、YAML 和审计仍不包含原值。"""
    install()
    with serve() as client:
        _login(client, tmp_path)
        for settings in ({'site': 'qa'}, {'site': 'qa', 'signing': ' '}, _NEW['settings'] | {'other': _KEY}):
            response = client.post(_SOURCES, json=_NEW | {'settings': settings})
            assert response.status_code == 422 and _KEY not in response.text
        created = client.post(_SOURCES, json=_NEW).raise_for_status()
        one = created.json()
        assert one == {'id': one['id'], 'name': '研发构建', 'enabled': False,
                       'type': 'build', 'settings': {'site': 'qa'}}
        path = f"{_SOURCES}/{one['id']}"
        assert client.patch(path, json={'secret': _KEY}).status_code == 422
        assert client.patch(path, json={'settings': {'other': 'a'}}).status_code == 422
        changed = client.patch(path, json={'settings': {'site': 'beta', 'signing': _KEY + '-new'},
                                           'enabled': True}).raise_for_status()
        assert client.post(path + '/credentials').raise_for_status().json() == {'signing': _KEY + '-new'}
        public = client.get(_SOURCES)
        config = (tmp_path / 'config/gateway.yaml').read_text()
        assert public.json() == yaml.safe_load(config)['sources'] == [one | {
            'enabled': True, 'settings': {'site': 'beta'}}]
        audit = client.get('/api/admin/audit')
        assert {'source.create', 'source.enable', 'source.update', 'source.rotate'} <= {
            row['action'] for row in audit.json()}
        assert _KEY not in config + created.text + changed.text + public.text + audit.text


def _report(client, source, key=_KEY, **fields):
    """用 key 为覆盖 fields 后的样例签名，上报给 client 下的 source；返回 HTTP 响应，网络错误透传。"""
    payload = json.loads((_SAMPLE / 'sample.json').read_bytes()) | fields
    body = json.dumps(payload, indent=2).encode()
    signature = hmac.digest(key.encode(), body, 'sha256').hex()
    return client.post('/hooks/' + source, content=body, headers={'X-Build-Signature': signature})


def test_external_yaml_and_credentials(serve, tmp_path, install):
    """清单约束覆盖编辑器、手改和回滚；轮换后签名密钥不能混入或随历史恢复。"""
    install()
    config = '/api/admin/config'
    with serve() as client:
        _login(client, tmp_path)
        source = client.post(_SOURCES, json=_NEW | {'enabled': True}).raise_for_status().json()
        original = client.get(config).json()
        assert yaml.safe_load(original['yaml'])['sources'] == [source]
        for settings in [{'site': 'qa', 'signing': 'private-test'}, {'site': 'qa', 'other': 'private-test'},
                         {}, {'site': ' '}]:
            draft = yaml.safe_load(original['yaml'])
            draft['sources'][0]['settings'] = settings
            rejected = client.put(config, json={'version': original['version'], 'yaml': yaml.safe_dump(draft)})
            assert rejected.status_code == 422 and 'sources[0].settings' in rejected.text
            assert 'private-test' not in rejected.text
        new_key = 'fictional-rotated'
        client.patch(f"{_SOURCES}/{source['id']}", json={'settings': {'signing': new_key}}).raise_for_status()
        path = tmp_path / 'config/gateway.yaml'
        path.write_text(original['yaml'].replace('site: qa', 'site: beta'))
        _report(client, source['id'], new_key).raise_for_status()
        assert _records(client)[0]['data']['site'] == 'beta'
        current = client.get(config).json()
        history = config + '/versions'
        client.post(f"{history}/{original['version']}/rollback",
                    json={'version': current['version']}).raise_for_status()
        assert _report(client, source['id']).status_code == 401
        _report(client, source['id'], new_key, change_id='change-43').raise_for_status()
        assert _records(client)[0]['data']['site'] == 'qa'
        snapshots = ''.join(client.get(f"{history}/{v['version']}").text for v in client.get(history).json())
        for secret in (_KEY, new_key, 'private-test'):
            assert secret not in snapshots + client.get(config + '/export').text


def test_signed_event_after_enable_and_restart(serve, tmp_path, install):
    """启用立即生效，重启保留；签名与去重按实例隔离，同一构建不同变化独立接收。"""
    install()
    with serve() as client:
        _login(client, tmp_path)
        one = client.post(_SOURCES, json=_NEW).raise_for_status().json()['id']
        assert _report(client, one).status_code == 403
        client.patch(f'{_SOURCES}/{one}', json={'enabled': True}).raise_for_status()
        assert _report(client, one, 'other').status_code == 401
        assert _report(client, one, action='passed').status_code == 422
        missing = _report(client, one, build={'id': '1', 'name': 'sample'})
        assert missing.status_code == 422 and 'build.owner' in missing.text and '缺失' in missing.text
        assert not _records(client)
        receipt = _report(client, one, source_id='forged')
        assert receipt.status_code == 202
        [event] = _records(client)
        assert event['trace_id'] == receipt.json()['trace_id']
        assert event['source_id'] == one and event['event_id'] == 'change-42'
        assert event['type'] == 'build.failed' and event['actor'] == 'alice'
        assert event['occurred_at'] == '2026-12-14T09:30:00+08:00'
        assert event['data']['build']['owner'] == 'bob' and event['status'] == 'unmatched'
        two = client.post(_SOURCES, json=_NEW | {'enabled': True}).raise_for_status().json()['id']
        client.patch(f'{_SOURCES}/{two}', json={'settings': {'signing': 'different'}}).raise_for_status()
    install('broken', id='another', code='raise SystemExit()')
    with serve() as client:
        client.post('/api/login', json=_ACCOUNT).raise_for_status()
        assert _report(client, one, request_id='req-2').json() == {
            'duplicate': True, 'trace_id': event['trace_id']}
        assert _report(client, two).status_code == 401
        assert not _report(client, two, 'different').raise_for_status().json()['duplicate']
        assert not _report(client, one, change_id='change-43').raise_for_status().json()['duplicate']
        assert len(_records(client)) == 3
        assert _KEY not in client.get(_EVENTS).text


def test_dynamic_form_and_tracking(serve, tmp_path, install):
    """窄屏下按清单配置并编辑外置事件源，原地址和签名密钥仍可接收事件。"""
    fields = json.loads((_SAMPLE / 'manifest.json').read_bytes())['settings']
    install(settings=fields | {'tenant': {'label': '租户代号'}})
    install('legacy', id='legacy', api_version=42)
    with serve() as client, sync_playwright() as playwright:
        _login(client, tmp_path)
        browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
        page = browser.new_page(viewport={'width': 390, 'height': 844})
        page.goto(str(client.base_url))
        page.get_by_label('管理员账号').fill(_ACCOUNT['username'])
        page.get_by_label('密码', exact=True).fill(_ACCOUNT['password'])
        page.get_by_role('button', name='登录', exact=True).click()
        page.get_by_role('link', name='事件源', exact=True).click(timeout=4000)
        expect(page.get_by_text('接口版本不兼容', exact=False)).to_be_visible()
        form = page.get_by_role('region', name='构建平台')
        expect(form).to_contain_text('1.0.0')
        form.get_by_text('字段与示例').click()
        for text in ('build.failed', 'data.build.owner', 'data.build.name', 'change-42'):
            expect(form.get_by_text(text, exact=False).first).to_be_visible()
        form.get_by_label('实例名称').fill('研发构建')
        form.get_by_label('租户代号').fill('tenant-a')
        form.get_by_label('站点名称').fill('qa')
        secret = form.get_by_label('签名密钥')
        expect(secret).to_have_attribute('type', 'password')
        secret.fill(_KEY)
        form.get_by_role('button', name='添加事件源').click()
        card = page.get_by_role('article', name='研发构建')
        expect(card.get_by_text('已停用')).to_be_visible()
        expect(secret).to_have_value('')
        card.get_by_role('button', name='启用').click()
        expect(card.get_by_text('已启用')).to_be_visible()
        address = card.locator('.catalog-description').inner_text()
        card.get_by_role('button', name='编辑').click()
        editor = page.get_by_role('dialog', name='编辑事件源')
        expect(editor.get_by_label('签名密钥')).to_have_value('')
        editor.get_by_role('button', name='查看当前凭据').click()
        expect(editor.get_by_role('textbox', name='当前签名密钥', exact=True)).to_have_value(_KEY)
        expect(editor.get_by_role('group', name='当前凭据').get_by_role('textbox')).to_have_count(1)
        editor.get_by_role('button', name='隐藏当前凭据').click()
        expect(editor.get_by_label('实例名称')).to_have_value('研发构建')
        expect(editor.get_by_label('站点名称')).to_have_value('qa')
        editor.get_by_label('实例名称').fill('研发构建主站')
        editor.get_by_label('站点名称').fill('qa-updated')
        editor.get_by_role('button', name='保存事件源').click()
        card = page.get_by_role('article', name='研发构建主站')
        expect(card.get_by_text('事件源已保存')).to_be_visible()
        expect(card.get_by_text(address, exact=True)).to_be_visible()
        assert _KEY not in page.content()
        [source] = yaml.safe_load((tmp_path / 'config/gateway.yaml').read_text())['sources']
        assert source['settings'] == {'tenant': 'tenant-a', 'site': 'qa-updated'}
        receipt = _report(client, source['id']).raise_for_status().json()
        _records(client)
        page.get_by_role('link', name='事件记录', exact=True).click()
        page.get_by_role('button', name='查看详情：').click(timeout=4000)
        expect(page.get_by_text(receipt['trace_id'], exact=True)).to_be_visible()
        expect(page.get_by_text('qa-updated', exact=False)).to_be_visible()
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        browser.close()


def test_invalid_extension_cannot_break_records(serve, tmp_path, install):
    """拒绝无法用标准 JSON 展示的样例或事件，避免一个适配器导致整个列表不可读。"""
    install('bad-example', id='nan', example={'counter': float('nan')})
    install('bad-event', id='broken', code="""
from gateway.adapter_sdk import SourceEvent

def parse(request):
    return SourceEvent(event_id='broken-id', type='build.failed', actor=None, occurred_at=None,
                       data={'value': float('inf')})
""")
    install()
    with serve() as client:
        _login(client, tmp_path)
        catalog = client.get(_CATALOG).raise_for_status().json()
        assert 'bad-example' in catalog['errors']
        broken = client.post(_SOURCES, json=_NEW | {'type': 'broken', 'enabled': True}).json()
        assert _report(client, broken['id']).is_error
        assert not _records(client)
        good = client.post(_SOURCES, json=_NEW | {'enabled': True}).json()
        _report(client, good['id']).raise_for_status()
        assert _records(client)[0]['event_id'] == 'change-42'
