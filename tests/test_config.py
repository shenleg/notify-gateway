"""以宿主 YAML、真实 HTTP 和浏览器核对配置在各入口的生效边界。"""

import os

import yaml
from playwright.sync_api import expect, sync_playwright

from test_channels import CHANNELS, _create as _channel, _receiver
from test_delivery import _MAIN, _RULES, _bind, _push_route, _save_push, _wait_task
from test_sources import _ACCOUNT, _SECRET, _SOURCES, _create, _login, _push, _records


_CONFIG = '/api/admin/config'


def test_push_rule_reload_and_rollback(serve, tmp_path):
    """高级编辑不能绕过规则绑定；手改分支和回滚应改变真实推送的匹配与实收结果。"""
    with serve() as client, _receiver() as (url, received):
        _login(client, tmp_path)
        rule = _bind(client, url)
        _save_push(client, rule).raise_for_status()
        original = client.get(_CONFIG).json()
        assert yaml.safe_load(original['yaml'])['rules'] == [_push_route(rule)]
        for patch in ({'channel_ids': ['missing']}, {'source_id': 'missing'}):
            invalid = yaml.safe_load(original['yaml'])
            invalid['rules'][0].update(patch)
            response = client.put(_CONFIG, json={'version': original['version'], 'yaml': yaml.safe_dump(invalid)})
            assert response.status_code == 422 and 'rules[0]' in response.text
        path = tmp_path / 'config/gateway.yaml'
        changed = yaml.safe_load(original['yaml'])
        changed['rules'] = [_push_route(rule | {'branch': 'release'})]
        path.write_text(yaml.safe_dump(changed))
        assert client.get(_RULES).json() == changed['rules']
        _push(client, rule['source_id'], payload=_MAIN).raise_for_status()
        assert _records(client)[0]['status'] == 'filtered' and not received
        current = client.get(_CONFIG).json()
        client.post(f"{_CONFIG}/versions/{original['version']}/rollback",
                    json={'version': current['version']}).raise_for_status()
        event = _push(client, rule['source_id'], payload=_MAIN | {'after': 'd' * 40}).json()
        _wait_task(client, event['trace_id'], 'success')
        assert len(received) == 1


def test_people_reload_and_rollback(serve, tmp_path):
    """文件和表单必须拒绝相同的归属冲突；合法联系方式热加载和回滚立即影响解析。"""
    with serve() as client:
        _login(client, tmp_path)
        link = {'source_id': _create(client), 'account': 'alice'}
        person = client.post('/api/admin/people', json={
            'name': '示例', 'accounts': [link], 'email': 'old@example.test'}).raise_for_status().json()
        original = client.get(_CONFIG).json()
        path = tmp_path / 'config/gateway.yaml'
        for bad in [person | {'id': 'other'}, person | {'accounts': []},
                    person | {'id': 'other', 'accounts': [link | {'source_id': 'missing'}]},
                    person | {'id': 'other', 'accounts': [link | {'account': '***'}]}]:
            draft = yaml.safe_load(original['yaml'])
            draft['people'].append(bad)
            path.write_text(yaml.safe_dump(draft))
            result = client.get(_CONFIG).json()
            assert result['version'] == original['version'] and 'people' in result['error']
        path.write_text(original['yaml'].replace('old@example.test', 'new@example.test'))
        resolve = '/api/admin/people/resolve'
        assert client.post(resolve, json=link).json()['email'] == 'new@example.test'
        current = client.get(_CONFIG).json()
        client.post(f"{_CONFIG}/versions/{original['version']}/rollback",
                    json={'version': current['version']}).raise_for_status()
        assert client.post(resolve, json=link).json()['email'] == 'old@example.test'


def test_manual_edit_keeps_last_good_version(serve, tmp_path):
    """无重启启停实例；手改出错须指出位置，保留有效版本并允许修复。"""
    path = tmp_path / 'config/gateway.yaml'
    with serve() as client:
        _login(client, tmp_path)
        source = _create(client)
        enabled = path.read_text()
        disabled = enabled.replace('enabled: true', 'enabled: false')
        path.write_text(disabled)
        assert _push(client, source).status_code == 403
        path.write_text(enabled + 'broken: [private-invalid')
        assert _push(client, source).status_code == 403
        current = client.get(_CONFIG).raise_for_status().json()
        assert '行' in current['error'] and '列' in current['error'] and 'YAML' in current['error']
        assert 'private-invalid' not in str(current)
        assert yaml.safe_load(current['yaml']) == yaml.safe_load(disabled)
        assert 'private-invalid' in path.read_text()
    # 保留磁盘上的错误供排查；进程重启仍能恢复到最后一次通过校验的运行版本。
    with serve() as client:
        client.post('/api/login', json=_ACCOUNT).raise_for_status()
        assert _push(client, source).status_code == 403
        assert client.get(_CONFIG).json()['version'] == current['version']
        path.write_text(enabled)
        assert _push(client, source).status_code == 202
        fixed = client.get(_CONFIG).json()
        assert fixed['error'] is None and fixed['version'] > current['version']
        assert any(row['action'] == 'config.reload' and row['success']
                   for row in client.get('/api/admin/audit').json())
    # 宿主配置挂载异常时不能把已有实例悄悄重置成新安装默认值。
    path.rename(path.with_suffix('.offline'))
    with serve() as client:
        client.post('/api/login', json=_ACCOUNT).raise_for_status()
        assert _push(client, source).status_code == 202
        assert 'gateway.yaml' in client.get(_CONFIG).json()['error']


def test_reject_unsafe_file_as_a_whole(serve, tmp_path):
    """手改必须严格校验所有配置，不因重复键、凭据字段或串用渠道令牌污染历史。"""
    with serve() as client, _receiver() as (url, received):
        _login(client, tmp_path)
        source = _create(client)
        _channel(client, url, auth='bearer', token='fictional-token')
        path = tmp_path / 'config/gateway.yaml'
        valid = path.read_text()
        current = client.get(_CONFIG).json()
        for text, where in [
            (valid.replace('name: 研发\n  enabled: true', 'name: 研发\n  enabled: "false"'), 'sources[0].enabled'),
            (valid.replace('type: gitea', 'type: unknown'), 'sources[0].type'),
            (valid.replace(source, 'unbound'), 'sources[0].id'),
            (valid.replace('type: gitea', 'type: gitea\n  secret: private-input'), 'sources[0]'),
            (valid.replace('auth: bearer', 'auth: bearer\n  token: private-input'), 'channels[0]'),
            (valid.replace(url, url + '?key=private-input'), 'channels[0].url'),
            (valid.replace(url, url + '/other'), 'channels[0].url'),
            (valid + 'sensitive_fields: [" "]', 'sensitive_fields'),
            (valid + 'gateway_name: 重复键', '重复'),
            (valid + 'bad: !!bool private-input', 'YAML'),
            (valid + 'bad: !!timestamp private-input', 'YAML'),
            (valid + 'password: private-input', '根'),
            (valid.replace('内网通知网关', '""'), 'gateway_name'),
            (valid.replace('sources:', 'unregistered:'), 'sources'),
        ]:
            path.write_text(text)
            result = client.get(_CONFIG).raise_for_status().json()
            assert result['version'] == current['version'] and result['yaml'] == current['yaml']
            assert where in result['error'] and 'private-input' not in str(result)
        assert client.get(CHANNELS).json()[0]['url'] == url and not received
        for path in (tmp_path / 'data').glob('*'):
            for sample in (_SECRET, 'fictional-token', 'private-input'):
                assert sample.encode() not in path.read_bytes()


def test_editor_checks_before_commit_and_updates_redaction(serve, tmp_path):
    """整份 YAML 校验先于写盘；编辑器不能覆盖新版本，热更脱敏字段立即作用于事件与访问日志。"""
    with serve() as client:
        assert client.get(_CONFIG).status_code == client.put(_CONFIG, json={}).status_code == 401
        _login(client, tmp_path)
        source = _create(client)
        path = tmp_path / 'config/gateway.yaml'
        original = path.read_text()
        version = client.get(_CONFIG).json()['version']
        for broken in [original + 'token: accidental-private', original + 'bad: [accidental-private',
                       original.replace('type: gitea', 'type: gitea\n  secret: accidental-private'),
                       original + 'sensitive_fields: ["a,b"]']:
            response = client.put(_CONFIG, json={'version': version, 'yaml': broken})
            assert response.status_code == 422 and 'accidental-private' not in response.text
            assert path.read_text() == original
        changes = {'version': version, 'yaml': original.replace('研发', '开发') + 'sensitive_fields: [actor, path]'}
        saved = client.put(_CONFIG, json=changes).raise_for_status().json()
        assert saved['version'] > version and yaml.safe_load(saved['yaml']) == yaml.safe_load(path.read_text())
        assert client.get(_SOURCES).json()[0]['name'] == '开发'
        assert client.get('/api/admin/logs/settings').json()['sensitive_fields'] == ['actor', 'path']
        assert client.put(_CONFIG, json={'version': version, 'yaml': original}).status_code == 409
        assert _push(client, source).status_code == 202
        assert client.get('/api/admin/events').json()[0]['actor'] == '***'
        assert client.get('/api/admin/logs/access').json()[0]['path'] == '***'
        path.write_text(original + 'sensitive_fields: [login]')
        assert client.get('/api/admin/logs/settings').json()['sensitive_fields'] == ['login']
        rows = [row for row in client.get('/api/admin/audit').json() if row['action'] == 'config.save']
        # 最后一次提交来自过期草稿；成功记录前的每一次非法输入也须留痕。
        assert [row['success'] for row in rows] == [False, True, False, False, False, False]
        assert all(row['actor'] == _ACCOUNT['username'] for row in rows)


def test_rollback_and_export_never_restore_secrets(serve, tmp_path):
    """历史和导出只含普通配置；回滚后签名与真实出站请求使用轮换后的凭据。"""
    with serve() as client, _receiver() as (url, received):
        history = _CONFIG + '/versions'
        export = _CONFIG + '/export'
        assert client.get(history).status_code == client.get(export).status_code == 401
        _login(client, tmp_path)
        source = _create(client)
        channel = _channel(client, url, auth='bearer', token='fictional-old-token')
        original = client.get(_CONFIG).json()
        client.patch(f'{_SOURCES}/{source}', json={'enabled': False, 'secret': 'fictional-new'}).raise_for_status()
        assert _push(client, source).status_code == 403
        form = {'type': 'webhook', 'url': url, 'name': '研发', 'auth': 'bearer', 'enabled': False}
        client.put(f'{CHANNELS}/{channel}', json=form | {'token': 'fictional-new-token'}).raise_for_status()
        versions = client.get(history).raise_for_status().json()
        assert versions[0]['version'] > original['version']
        old = f"{history}/{original['version']}"
        assert client.get(old).json()['yaml'] == original['yaml']
        result = client.post(old + '/rollback', json={'version': versions[0]['version']}).raise_for_status().json()
        assert result['version'] > versions[0]['version'] and result['yaml'] == original['yaml']
        assert _push(client, source).status_code == 401
        assert _push(client, source, 'fictional-new').status_code == 202
        client.post(CHANNELS + '/test', json={'channel_id': channel}).raise_for_status()
        assert received[0][1]['Authorization'] == 'Bearer fictional-new-token'
        exported = client.get(export).raise_for_status()
        assert 'attachment' in exported.headers['content-disposition']
        assert exported.text == (tmp_path / 'config/gateway.yaml').read_text() == result['yaml']
        snapshots = ''.join(client.get(f"{history}/{row['version']}").text for row in versions)
        audit = client.get('/api/admin/audit').json()
        assert {'config.rollback', 'config.export'} <= {row['action'] for row in audit if row['success']}
        for secret in (_SECRET, 'fictional-new', 'fictional-old-token', _ACCOUNT['password']):
            assert secret not in snapshots + str(audit) + exported.text + str(versions)


def test_browser_config(serve, tmp_path):
    """在窄屏浏览器完成表单与 YAML 互改、手改刷新、错误回退、预览回滚和真实下载。"""
    with serve() as client, sync_playwright() as playwright:
        _login(client, tmp_path)
        browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
        page = browser.new_page(viewport={'width': 390, 'height': 844})
        page.goto(str(client.base_url))
        page.get_by_label('管理员账号').fill(_ACCOUNT['username'])
        page.get_by_label('密码', exact=True).fill(_ACCOUNT['password'])
        page.get_by_role('button', name='登录', exact=True).click()
        page.get_by_role('link', name='事件源', exact=True).click()
        page.get_by_label('实例名称').fill('样例来源')
        page.get_by_label('Webhook 密钥').fill(_SECRET)
        page.get_by_role('button', name='添加事件源').click()
        expect(page.get_by_role('heading', name='样例来源')).to_be_visible()
        original = client.get(_CONFIG).json()
        page.get_by_role('link', name='配置管理').click(timeout=3000)
        editor = page.get_by_label('高级 YAML 编辑器')
        expect(editor).to_have_value(original['yaml'])
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        await_save = page.get_by_role('button', name='保存配置')
        editor.fill(original['yaml'] + 'bad: [')
        await_save.click()
        expect(page.get_by_role('alert')).to_contain_text('行')
        editor.fill(original['yaml'].replace('样例来源', '新来源').replace('内网通知网关', '新网关'))
        await_save.click()
        expect(page.get_by_role('status')).to_contain_text('已保存')
        page.get_by_role('link', name='事件源', exact=True).click()
        expect(page.get_by_role('heading', name='新来源')).to_be_visible()
        page.get_by_role('link', name='网关管理').click()
        expect(page.get_by_label('网关名称')).to_have_value('新网关')
        page.get_by_role('link', name='配置管理').click()
        path = tmp_path / 'config/gateway.yaml'
        changed = path.read_text().replace('enabled: true', 'enabled: false')
        path.write_text(changed)
        refresh = page.get_by_role('button', name='刷新配置')
        refresh.click()
        expect(editor).to_have_value(changed)
        path.write_text(changed + 'token: accidental-private')
        refresh.click()
        expect(page.get_by_role('alert')).to_contain_text('未生效')
        assert 'accidental-private' not in page.content()
        page.get_by_label('历史版本').select_option(str(original['version']))
        expect(page.get_by_label('历史配置')).to_have_value(original['yaml'])
        page.get_by_role('button', name='回滚到此版本').click()
        page.get_by_role('button', name='确认回滚').click()
        expect(editor).to_have_value(original['yaml'])
        expect(page.get_by_role('alert')).to_have_count(0)
        with page.expect_download() as download:
            page.get_by_role('link', name='导出 YAML').click()
        assert download.value.path().read_text() == original['yaml'] == path.read_text()
        assert _SECRET not in original['yaml'] + page.content()
        browser.close()
