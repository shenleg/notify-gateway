"""用独立公开契约、双端实装和真实 HTTP 收件端验证外置渠道。"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from playwright.sync_api import expect, sync_playwright

from test_channels import CHANNELS, _create, _receiver
from test_sources import _ACCOUNT, _login


_SAMPLE = Path('examples/channels/robot')
_TOKEN = 'fictional-channel-only'
_CATALOG = CHANNELS + '/adapters'


@pytest.fixture
def mount(tmp_path, monkeypatch):
    """在 tmp_path 为网关设置独立扩展根，返回清单安装函数；文件错误透传。"""
    root = tmp_path / 'extensions'
    monkeypatch.setenv('GATEWAY_ADAPTERS', str(root))

    def install(folder='robot', *, code=None, **changes):
        """在 folder 写入覆盖 changes 后的清单与可选 code，返回目录；文件错误透传。"""
        directory = root / 'channels' / folder
        directory.mkdir(parents=True)
        manifest = json.loads((_SAMPLE / 'manifest.json').read_text()) | changes
        (directory / 'manifest.json').write_text(json.dumps(manifest))
        (directory / 'adapter.py').write_text(code or (_SAMPLE / 'adapter.py').read_text())
        return directory

    return install


def test_discover_channels(serve, tmp_path, mount):
    """重启发现，拒绝遮盖内置渠道、加载异常及没有公开固定地址的清单，内置发送仍可用。"""
    with serve() as client:
        assert client.get(_CATALOG).status_code == 401
        _login(client, tmp_path)
        mount()
        assert not client.get(_CATALOG).raise_for_status().json()['adapters']
    mount('collision', id='webhook')
    mount('fault', id='fault', code="raise RuntimeError('private-fault')")
    mount('duplicate-a', id='duplicate')
    mount('duplicate-b', id='duplicate')
    mount('dependency', id='dependency', requires=['missing_notify_test_dependency'])
    mount('invalid', id='invalid', settings={'address': {'label': '目标', 'sensitive': True}})
    with serve() as client, _receiver() as (url, received):
        client.post('/api/login', json=_ACCOUNT).raise_for_status()
        catalog = client.get(_CATALOG).raise_for_status().json()
        [adapter] = catalog['adapters']
        assert adapter['id'] == 'robot' and adapter['version'] == '1.0.0'
        assert adapter['settings']['token']['sensitive']
        errors = catalog['errors']
        assert '内置' in errors['collision'] and '加载' in errors['fault'] and '清单' in errors['invalid']
        assert '标识重复' in errors['duplicate-a'] and '标识重复' in errors['duplicate-b']
        assert '缺少依赖' in errors['dependency']
        log = client.get('/api/admin/logs/system').text
        assert all(folder in log for folder in errors) and 'private-fault' not in log + str(errors)
        assert not client.get(CHANNELS).json()
        client.post(CHANNELS + '/test', json={'channel_id': _create(client, url)}).raise_for_status()
        assert len(received) == 1


def test_dynamic_channel_form(serve, tmp_path, mount):
    """已构建前端仅通过清单展示新字段，保存、编辑和显式测试都不回填凭据。"""
    fields = json.loads((_SAMPLE / 'manifest.json').read_text())['settings']
    mount(settings=fields | {'tenant': {'label': '租户代号'}})
    mount('legacy', id='legacy', api_version=42)
    with serve() as client, _receiver() as (url, received), sync_playwright() as playwright:
        _login(client, tmp_path)
        browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
        page = browser.new_page(viewport={'width': 390, 'height': 844})
        page.goto(str(client.base_url))
        page.get_by_label('管理员账号').fill(_ACCOUNT['username'])
        page.get_by_label('密码', exact=True).fill(_ACCOUNT['password'])
        page.get_by_role('button', name='登录', exact=True).click()
        page.get_by_role('link', name='投递渠道', exact=True).click(timeout=4000)
        expect(page.get_by_text('接口版本不兼容', exact=False)).to_be_visible()
        page.get_by_role('button', name='新增消息机器人').click()
        page.get_by_label('渠道名称').fill('构建机器人')
        page.get_by_label('机器人地址').fill(url)
        page.get_by_label('租户代号').fill('qa')
        page.get_by_label('机器人密钥').fill(_TOKEN)
        page.get_by_label('启用渠道').check()
        page.get_by_role('button', name='保存渠道').click()
        page.get_by_role('button', name='编辑构建机器人').click()
        expect(page.get_by_label('租户代号')).to_have_value('qa')
        expect(page.get_by_label('机器人密钥')).to_have_value('')
        page.get_by_role('button', name='取消').click()
        [channel] = client.get(CHANNELS).raise_for_status().json()
        page.get_by_label('测试目标').select_option(channel['id'])
        page.get_by_role('button', name='发送测试消息').click()
        expect(page.get_by_text('机器人已接收', exact=False)).to_be_visible()
        assert len(received) == 1 and received[0][1]['X-Robot-Key'] == _TOKEN
        assert channel['settings'] == {'address': url, 'tenant': 'qa'}
        browser.close()


def _form(url):
    """返回以 url 为目标的虚构机器人设置，不访问外部资源。"""
    return {'type': 'robot', 'name': '发布群', 'settings': {'address': url, 'token': _TOKEN}}


def test_instance_authorization(serve, tmp_path, mount):
    """表单与 YAML 使用同一地址，换址和回滚不能携带另一个端点的凭据。"""
    mount()
    with serve() as client:
        _login(client, tmp_path)
        old, new = 'https://robot.invalid/a', 'https://robot.invalid/b'
        form = _form(old)
        for changes in ({'address': old}, {'address': old, 'token': _TOKEN, 'extra': 'unsafe'},
                        {'address': old + '?key=secret', 'token': _TOKEN}):
            assert client.post(CHANNELS, json=form | {'settings': changes}).status_code == 422
        item = client.post(CHANNELS, json=form).raise_for_status().json()
        assert not item['enabled'] and item['settings'] == {'address': old}
        path = f"{CHANNELS}/{item['id']}"
        assert client.post(CHANNELS + '/test', json={'channel_id': item['id']}).status_code == 422
        config = '/api/admin/config'
        original = client.get(config).json()
        for replacement in (new, old + '\n    token: ' + _TOKEN):
            draft = {'version': original['version'], 'yaml': original['yaml'].replace(old, replacement)}
            response = client.put(config, json=draft)
            assert response.status_code == 422 and _TOKEN not in response.text
        assert client.put(path, json=form | {'settings': {'address': new}}).status_code == 422
        client.put(path, json=_form(new) | {'enabled': True}).raise_for_status()
        updated = client.get(config).json()
        assert client.post(f"{config}/versions/{original['version']}/rollback",
                           json={'version': updated['version']}).status_code == 422
        text = (tmp_path / 'config/gateway.yaml').read_text()
        assert client.get(CHANNELS).json() == yaml.safe_load(text)['channels'] == [
            item | {'enabled': True, 'settings': {'address': new}}]
        audit = client.get('/api/admin/audit').json()
        assert {'channel_create', 'channel_update'} <= {row['action'] for row in audit}
        assert _TOKEN not in text + str(audit) + str(original) + client.get(config + '/export').text


def test_channel_attempt_isolation(serve, tmp_path, mount):
    """损坏的渠道入口和不合规的结果只影响本次尝试，原始凭据不能进入记录。"""
    mount('crash', id='crash', code="def send(request): raise SystemExit(request.settings['token'])")
    mount('invalid-result', id='invalid-result', code="def send(request): return {'status': 'success'}")
    mount('echo', id='echo', code="from gateway.adapter_sdk import SendResult\n"
          "def send(request): return SendResult('permanent', '拒绝：' + request.settings['token'], 403)")
    with serve() as client, _receiver() as (url, received):
        _login(client, tmp_path)
        for adapter, status in [('crash', 'unknown'), ('invalid-result', 'unknown'), ('echo', 'permanent')]:
            channel = client.post(CHANNELS, json=_form(url) | {'type': adapter, 'enabled': True})
            response = client.post(CHANNELS + '/test', json={'channel_id': channel.raise_for_status().json()['id']})
            assert response.raise_for_status().json()['status'] == status
            assert _TOKEN not in response.text
        client.post(CHANNELS + '/test', json={'channel_id': _create(client, url)}).raise_for_status()
        assert len(received) == 1
        records = client.get(CHANNELS + '/tests').raise_for_status()
        assert _TOKEN not in records.text and [item['status'] for item in records.json()] == [
            'success', 'permanent', 'unknown', 'unknown']


def test_standalone_channel(tmp_path):
    """仅提供公开接口，演示渠道按固定目标发送一次，拒绝不误判为成功。"""
    sdk = tmp_path / 'gateway/adapter_sdk.py'
    sdk.parent.mkdir()
    sdk.write_bytes(Path('gateway/adapter_sdk.py').read_bytes())
    with _receiver(403) as (url, received):
        subprocess.run([sys.executable, '-I', '-c', '''
import importlib.util, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from gateway.adapter_sdk import ChannelManifest, ChannelRequest, SendResult, discover
assert importlib.util.find_spec('gateway.app') is None
channels, errors = discover(Path(sys.argv[2]), ChannelManifest, 'send', {'webhook'})
assert not errors, errors
robot = channels['robot']
request = ChannelRequest(sys.argv[3], '构建失败', 'n-example', 'd-example', {'token': sys.argv[4]})
result = robot.handler(request)
assert isinstance(result, SendResult) and result.status == 'permanent' and result.http_status == 403
''', str(tmp_path), str(_SAMPLE.parent.resolve()), url, _TOKEN], check=True)
        [(path, headers, body)] = received
        assert path == '/receive' and headers['X-Robot-Key'] == _TOKEN
        assert body == {'text': '构建失败', 'notification_id': 'n-example', 'delivery_id': 'd-example'}
