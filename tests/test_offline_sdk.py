"""只用下载物与同一镜像验证断网正式投递。

复现：先构建本地运行镜像，再用 OFFLINE_SDK_IMAGE=<镜像> python -m pytest -s tests/test_offline_sdk.py。
需要本机 Docker 和 Chromium。停止但不删除本次容器，保留下载包及运行目录供检查。
"""

import hashlib
import hmac
import json
import os
import shutil
import subprocess
import time
from contextlib import ExitStack
from pathlib import Path
from uuid import uuid4
from zipfile import ZipFile

import httpx
import pytest
import yaml
from playwright.sync_api import expect, sync_playwright

_IMAGE = os.getenv('OFFLINE_SDK_IMAGE')
_ACCOUNT = {'username': 'offline-dev', 'password': 'fictional-offline-password'}
_SOURCE_KEY = 'fictional-source-signature'
_CHANNEL_KEY = 'fictional-robot-auth'
_RECEIVER = '''
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
class Receiver(BaseHTTPRequestHandler):
    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        print(json.dumps({'path': self.path, 'auth_ok': self.headers.get('X-Lab-Key') ==
                         'fictional-robot-auth', 'payload': payload}), flush=True)
        self.send_response(202)
        self.end_headers()
HTTPServer(('127.0.0.1', 8090), Receiver).serve_forever()
'''


def _docker(*args, cwd=None, check=True):
    """运行 Docker 命令 args，可设独立 cwd；返回 stdout，默认命令非零时抛异常。"""
    return subprocess.run(['docker', *args], cwd=cwd, check=check, text=True,
                          stdout=subprocess.PIPE, timeout=60).stdout.strip()


def _until(read, predicate):
    """轮询公开接口 read 直到满足 predicate；网络短暂未就绪可再读，超时抛 AssertionError。"""
    deadline = time.monotonic() + 15  # 给容器首次启动与异步投递留出时间。
    while time.monotonic() < deadline:
        try:
            result = read()
            if predicate(result):
                return result
        except httpx.TransportError:
            pass
        time.sleep(.1)
    raise AssertionError('容器响应或投递结果未就绪')


@pytest.mark.skipif(not _IMAGE, reason='指定已构建的 OFFLINE_SDK_IMAGE 才运行容器交付验收')
def test_download_to_offline_external_delivery(tmp_path):
    """下载后独立改写两端，隔离测试、部署并用浏览器核实真实正式投递。"""
    name = 'sdk34-' + uuid4().hex[:10]
    runtime, mounted, package, candidate = (tmp_path / part for part in ('runtime', 'mounted', 'package', 'work'))
    for directory in (runtime, mounted, package, candidate):
        directory.mkdir()
    image_id = _docker('image', 'inspect', _IMAGE, '-f', '{{.Id}}')
    _docker('network', 'create', '--internal', name)
    assert _docker('network', 'inspect', name, '-f', '{{.Internal}}') == 'true'

    def start_gateway(stack, stage):
        """在隔离网络启动 stage，注册停止操作并返回健康网关的 HTTP 客户端；启动失败透传。"""
        container = f'{name}-{stage}'
        _docker('run', '-d', '--name', container, '--pull', 'never', '--read-only', '--network', name,
                '--user', f'{os.getuid()}:{os.getgid()}',
                '--mount', f'type=bind,src={runtime},dst=/runtime',
                '--mount', f'type=bind,src={mounted},dst=/adapters,readonly', image_id, cwd=tmp_path)
        stack.callback(_docker, 'stop', container, check=False)
        assert _docker('inspect', '-f', '{{.Image}}', container) == image_id
        ip = _docker('inspect', '-f', '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}', container)
        client = stack.enter_context(httpx.Client(base_url=f'http://{ip}:8080', trust_env=False))
        _until(lambda: client.get('/health/ready'), lambda response: response.is_success)
        return container, client

    def login_page(browser, client):
        """仅允许访问网关 client 同源，登录后返回页面；浏览器未完成登录时测试失败。"""
        page = browser.new_page()
        origin = str(client.base_url).rstrip('/')
        page.route('**/*', lambda route: route.continue_() if route.request.url.startswith(origin + '/')
                   else route.abort())
        page.goto(origin)
        page.get_by_label('管理员账号').fill(_ACCOUNT['username'])
        page.get_by_label('密码', exact=True).fill(_ACCOUNT['password'])
        page.get_by_role('button', name='登录', exact=True).click()
        return page

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
        with ExitStack() as first:
            _, client = start_gateway(first, 'before')
            bootstrap = (runtime / 'credentials/bootstrap').read_text().strip()
            client.post('/api/setup', json=_ACCOUNT | {'token': bootstrap}).raise_for_status()
            client.post('/api/login', json=_ACCOUNT).raise_for_status()
            baseline = client.post('/api/admin/sources', json={
                'type': 'webhook', 'name': '既有入站实例', 'enabled': True,
                'settings': {'auth': 'bearer', 'secret': 'fictional-baseline-only'},
                'mapping': {'event_id': 'id', 'type_path': 'action', 'actor': 'actor', 'occurred_at': 'time',
                            'types': {'ping': 'lab.ping'}, 'fields': {}},
            }).raise_for_status().json()
            page = login_page(browser, client)
            page.get_by_role('link', name='开发指南').click()
            page.get_by_role('button', name='契约测试').click()
            expect(page.get_by_text('--network none', exact=False)).to_be_visible()
            with page.expect_download() as result:
                page.get_by_role('link', name='下载开发包').click()
            archive_path = tmp_path / 'download.zip'
            result.value.save_as(archive_path)
            sha = hashlib.sha256(archive_path.read_bytes()).hexdigest()
            expect(page.get_by_text(sha, exact=True)).to_be_visible()
            with ZipFile(archive_path) as archive:
                assert all(not Path(n).is_absolute() and '..' not in Path(n).parts for n in archive.namelist())
                archive.extractall(package)
            release = json.loads((package / 'release.json').read_text())
            expect(page.get_by_text(release['image_version'], exact=True)).to_be_visible()
            page.close()

        for kind, folder, adapter_id, label in (
            ('source', 'sources/build', 'lab-build', '离线构建来源'),
            ('channel', 'channels/robot', 'lab-robot', '离线机器人'),
        ):
            work = candidate / adapter_id
            shutil.copytree(package / 'examples' / folder, work)
            manifest_file = work / 'manifest.json'
            manifest = json.loads(manifest_file.read_text()) | {'id': adapter_id, 'name': label, 'version': '2.0.0'}
            if kind == 'source':
                manifest['settings']['site']['label'] = '实验站点'
                headers = ('X-Build-Signature', 'X-Lab-Signature')
            else:
                headers = ('X-Robot-Key', 'X-Lab-Key')
            # 两端都修改实际协议与对应夹具，而不只是重命名原示例。
            for filename in ('adapter.py', 'contract.json'):
                path = work / filename
                old, new = headers
                path.write_text(path.read_text().replace(old, new).replace(old.lower(), new.lower()))
            manifest_file.write_text(json.dumps(manifest, ensure_ascii=False))
            contract_name = name + '-contract-' + kind
            output = _docker('run', '--name', contract_name, '--pull', 'never', '--network', 'none',
                             '--no-healthcheck', '--read-only', '--mount', f'type=bind,src={work},dst=/candidate,readonly',
                             '--entrypoint', 'python', image_id, '-B', '-m', 'gateway.adapter_contract', kind,
                             '/candidate', cwd=candidate)
            print(kind, output)
            target = mounted / folder
            shutil.copytree(work, target)
            if kind == 'source':
                for bad, changes in (('duplicate-a', {'id': 'duplicate'}), ('duplicate-b', {'id': 'duplicate'}),
                                     ('missing', {'id': 'missing', 'requires': ['sdk34_missing_dependency']}),
                                     ('legacy', {'id': 'legacy', 'api_version': 99})):
                    other = mounted / 'sources' / bad
                    shutil.copytree(work, other)
                    (other / 'manifest.json').write_text(json.dumps(manifest | changes))

        with ExitStack() as installed:
            container, client = start_gateway(installed, 'after')
            receiver = name + '-receiver'
            _docker('run', '-d', '--name', receiver, '--pull', 'never', '--network', 'container:' + container,
                    '--read-only', '--no-healthcheck', '--entrypoint', 'python', image_id, '-B', '-c', _RECEIVER,
                    cwd=candidate)
            installed.callback(_docker, 'stop', receiver, check=False)
            client.post('/api/login', json=_ACCOUNT).raise_for_status()
            assert client.get('/api/admin/sources').raise_for_status().json() == [baseline]
            assert client.post('/hooks/' + baseline['id'],
                               json={'id': 'baseline-1', 'action': 'ping', 'actor': 'demo', 'time': '2026-12-01T00:00:00Z'},
                               headers={'Authorization': 'Bearer fictional-baseline-only'}).status_code == 202
            assert client.get('/api/admin/channels').raise_for_status().json() == []
            page = login_page(browser, client)
            page.get_by_role('link', name='事件源', exact=True).click()
            form = page.get_by_role('region', name='离线构建来源', exact=True)
            expect(form.get_by_role('heading', name='离线构建来源 · 2.0.0')).to_be_visible()
            for error in ('标识重复', '缺少依赖', '接口版本不兼容'):
                expect(page.get_by_text(error, exact=False).first).to_be_visible()
            diagnostics = client.get('/api/admin/logs/system').raise_for_status().text
            assert all(bad in diagnostics for bad in ('duplicate-a', 'duplicate-b', 'missing', 'legacy'))
            form.get_by_text('字段与示例').click()
            expect(form.get_by_text('负责人账号', exact=False)).to_be_visible()
            form.get_by_label('实例名称').fill('离线来源实例')
            form.get_by_label('实验站点').fill('lab')
            form.get_by_label('签名密钥').fill(_SOURCE_KEY)
            form.get_by_role('button', name='添加事件源').click()
            item = page.get_by_role('article', name='离线来源实例')
            expect(item.get_by_text('已停用')).to_be_visible()
            item.get_by_role('button', name='启用', exact=True).click()
            expect(item.get_by_text('已启用')).to_be_visible()
            page.get_by_role('link', name='投递渠道', exact=True).click()
            page.get_by_role('button', name='新增离线机器人').click()
            page.get_by_label('渠道名称').fill('离线渠道实例')
            address = 'http://127.0.0.1:8090/receive'
            page.get_by_label('机器人地址').fill(address)
            page.get_by_label('机器人密钥').fill(_CHANNEL_KEY)
            page.get_by_label('启用渠道').check()
            page.get_by_role('button', name='保存渠道').click()
            page.get_by_role('button', name='编辑离线渠道实例').click()
            expect(page.get_by_label('机器人密钥')).to_have_value('')
            before_sources = client.get('/api/admin/sources').raise_for_status().json()
            [source] = [entry for entry in before_sources if entry['type'] == 'lab-build']
            [channel] = client.get('/api/admin/channels').raise_for_status().json()
            assert source['enabled'] and channel['enabled']
            client.put('/api/admin/rules', json=[{'id': 'lab-delivery', 'enabled': True,
                       'source_id': source['id'], 'event_type': 'build.failed', 'channel_ids': [channel['id']]}]).raise_for_status()
            config_text = (runtime / 'config/gateway.yaml').read_text()
            config = yaml.safe_load(config_text)
            assert config['sources'] == before_sources and config['channels'] == [channel]
            assert source['settings'] == {'site': 'lab'} and channel['settings'] == {'address': address}
            assert _SOURCE_KEY not in config_text and _CHANNEL_KEY not in config_text

            sample = (package / 'examples/sources/build/sample.json').read_bytes()
            endpoint = '/hooks/' + source['id']
            assert client.post(endpoint, content=sample).status_code == 401
            signature = hmac.digest(_SOURCE_KEY.encode(), sample, 'sha256').hex()
            receipt = client.post(endpoint, content=sample, headers={'X-Lab-Signature': signature})
            assert receipt.status_code == 202
            trace_id = receipt.json()['trace_id']
            timeline_path = f'/api/admin/events/{trace_id}/timeline'
            timeline = _until(lambda: client.get(timeline_path).raise_for_status().json(),
                              lambda value: any(row['status'] == 'success' for row in value['deliveries']))
            [delivery] = timeline['deliveries']
            delivery_id, notification_id = delivery['delivery_id'], delivery['notification_id']
            assert timeline['parsed']['data']['site'] == 'lab'
            assert timeline['event']['trace_id'] == trace_id
            assert [(s['status'], s['http_status']) for s in timeline['steps'] if s['kind'] == 'attempt'] == [
                ('success', 202)]
            [received] = _docker('logs', receiver).splitlines()
            assert json.loads(received) == {'path': '/receive', 'auth_ok': True, 'payload': {
                'text': delivery['message'], 'delivery_id': delivery_id, 'notification_id': notification_id}}
            assert 'build.failed' in delivery['message']
            assert client.get(f'/api/admin/deliveries/{delivery_id}/timeline').raise_for_status().json() == timeline
            page.get_by_role('link', name='投递记录', exact=True).click()
            page.get_by_role('button', name=delivery_id).click()
            page.get_by_role('button', name='查看时间线').click()
            section = page.get_by_role('region', name='处理时间线')
            expect(section.get_by_text(trace_id, exact=True)).to_be_visible()
            expect(section.get_by_text('第 1 次尝试 · 发送成功 · HTTP 202', exact=False)).to_be_visible()
            expect(section.get_by_text(delivery_id, exact=True).first).to_be_visible()
            audit = client.get('/api/admin/audit').raise_for_status().json()
            assert {'source.create', 'source.enable', 'channel_create', 'rules.update'} <= {e['action'] for e in audit}
            assert any(e['action'] == 'development.download' and e['actor'] == _ACCOUNT['username']
                       and e['details'] == {'image_version': release['image_version'], 'sha256': sha} for e in audit)
            after = client.get('/api/admin/development').raise_for_status().json()
            assert (after['image_version'], after['sha256']) == (release['image_version'], sha)
            print(f'image={image_id} release={release["image_version"]} sha256={sha} '
                  f'trace_id={trace_id} notification_id={notification_id} delivery_id={delivery_id}')
        browser.close()
