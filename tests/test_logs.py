"""通过真实 HTTP、宿主机持久化目录和管理页面核对日志行为。"""

import os
from datetime import UTC, datetime
from pathlib import Path

import httpx
import yaml
from playwright.sync_api import expect, sync_playwright


_ACCOUNT = {'username': 'operator', 'password': 'fictitious-login-123'}


def _login(client: httpx.Client, home: Path) -> None:
    """用 home 的首次凭据接管并登录 client；无返回值，文件及 HTTP 错误透传。"""
    token = (home / 'credentials/bootstrap').read_text().strip()
    client.post('/api/setup', json={**_ACCOUNT, 'token': token}).raise_for_status()
    client.post('/api/login', json=_ACCOUNT).raise_for_status()


def test_system_history(serve, tmp_path):
    """系统日志仅管理员可查，重启后两次启动均可定位。"""
    with serve() as client:
        assert client.get('/api/admin/logs/system').status_code == 401
        _login(client, tmp_path)
        first = client.get('/api/admin/logs/system').raise_for_status().json()
        assert first[-1]['message'] == '网关启动'
        assert first[-1]['level'] == 'INFO' and first[-1]['time']
    with serve() as client:
        client.post('/api/login', json=_ACCOUNT).raise_for_status()
        entries = client.get('/api/admin/logs/system').raise_for_status().json()
        starts = [item for item in entries if item['message'] == '网关启动']
        assert starts[0] == first[-1] and starts[1]['time'] > starts[0]['time']


def test_access_and_audit(serve, tmp_path):
    """区分访问与操作，轮询查询自身不增加访问记录；磁盘上没有认证材料。"""
    with serve() as client:
        assert client.get('/api/admin/logs/access').status_code == 401
        token = (tmp_path / 'credentials/bootstrap').read_text().strip()
        _login(client, tmp_path)
        result = client.post('/api/login?token=private-query', headers={'Authorization': 'Bearer private-header'},
                             json={**_ACCOUNT, 'password': 'private-invalid'})
        assert result.status_code == 401
        audit = client.get('/api/admin/audit').raise_for_status().json()
        assert (audit[0]['action'], audit[0]['success']) == ('login', False)
        access = client.get('/api/admin/logs/access').raise_for_status().json()
        login = [row for row in access if row['path'] == '/api/login']
        assert [(row['method'], row['status']) for row in login] == [('POST', 401), ('POST', 200)]
        assert all(row['time'] and row['duration_ms'] >= 0 for row in login)
        client.get('/api/admin/logs/system').raise_for_status()
        assert client.get('/api/admin/logs/access').json() == access
        for folder in ['logs', 'data']:
            for path in (tmp_path / folder).glob('*'):
                if path.is_file():
                    data = path.read_bytes()
                    for value in [token, _ACCOUNT['password'], client.cookies['session'],
                                  'private-query', 'private-header', 'private-invalid']:
                        assert value.encode() not in data


def _storage_outage(client: httpx.Client, home: Path) -> httpx.Response:
    """短暂移开 home 下的数据挂载，返回 client 在故障期间的响应；文件或网络错误透传。"""
    data = home / 'data'
    offline = data.rename(home / 'offline')
    try:
        return client.get('/api/session?token=private-error')
    finally:
        offline.rename(data)


def test_exception_diagnostics(serve, tmp_path):
    """业务存储暂时不可用时，仍能从独立日志定位出错的接口和异常类型。"""
    with serve() as client:
        _login(client, tmp_path)
        result = _storage_outage(client, tmp_path)
        assert result.status_code == 500
        system = client.get('/api/admin/logs/system').raise_for_status()
        error = system.json()[-1]
        assert error['level'] == 'ERROR' and 'OperationalError' in error['message']
        assert 'GET /api/session' in error['message']
        assert 'private-error' not in result.text + system.text
        access = client.get('/api/admin/logs/access').raise_for_status().json()
        assert access[0]['path'] == '/api/session' and access[0]['status'] == 500


def test_diagnostics_redaction_before_storage(serve, tmp_path):
    """异常诊断在拼接系统日志前遮蔽路径和异常类型，恢复配置后也不泄露历史值。"""
    with serve() as client:
        _login(client, tmp_path)
        endpoint = '/api/admin/logs/settings'
        client.put(endpoint, json={'sensitive_fields': ['path', 'error']}).raise_for_status()
        assert _storage_outage(client, tmp_path).status_code == 500
        client.put(endpoint, json={'sensitive_fields': []}).raise_for_status()
        error = client.get('/api/admin/logs/system').raise_for_status().json()[-1]
        assert error['message'] == 'GET *** · HTTP 500 · ***'
        for path in (tmp_path / 'logs').glob('*'):
            contents = path.read_bytes()
            assert b'OperationalError' not in contents and b'/api/session' not in contents


def test_log_outage_does_not_change_committed_result(serve, tmp_path):
    """访问日志不可写不能把已生效的管理操作报告为失败，日志自身失败也不重入。"""
    with serve() as client:
        _login(client, tmp_path)
        logs = tmp_path / 'logs'
        offline = logs.rename(tmp_path / 'offline')
        try:
            result = client.put('/api/admin/settings', json={'gateway_name': '日志维护中'})
            assert result.status_code == 200
            failure = client.get('/api/admin/logs/access')
            assert failure.status_code == 500
            assert 'detail' in failure.json()
        finally:
            offline.rename(logs)
        assert client.get('/api/admin/settings').json()['gateway_name'] == '日志维护中'
        assert client.get('/api/admin/audit').json()[0]['action'] == 'settings'


def test_encoded_auth_path(serve, tmp_path):
    """异常客户端把查询串编码进路径也不能令认证字段明文落盘。"""
    with serve() as client:
        _login(client, tmp_path)
        assert client.get('/wrong%3Ftoken%3Daccidental-secret').status_code == 404
        records = client.get('/api/admin/logs/access').raise_for_status()
        assert 'accidental-secret' not in records.text
        assert records.json()[0]['path'] == '/wrong'
        for path in (tmp_path / 'logs').glob('*'):
            assert b'accidental-secret' not in path.read_bytes()


def test_business_redaction():
    """业务记录接口递归过滤认证材料和扩展字段，不篡改业务处理中的原始报文。"""
    from gateway.records.logs import redact

    record = {
        'headers': {'aUTHORIZATION': 'Bearer demo', 'Set-Cookie': 'session=test',
                    'X-Gitea-Signature': 'hmac', 'X-Api-Key': 'key', 'X-Trace': 'ref'},
        'jobs': [{'accessToken': 'sample', 'password': 'pw', 'webhook_secret': 'secret',
                  'employeeId': {'id': 42}, 'stage': 'build'}],
        'repository': 'demo',
    }
    assert redact(record, ['employee_id']) == {
        'headers': {'aUTHORIZATION': '***', 'Set-Cookie': '***',
                    'X-Gitea-Signature': '***', 'X-Api-Key': '***', 'X-Trace': 'ref'},
        'jobs': [{'accessToken': '***', 'password': '***', 'webhook_secret': '***',
                  'employeeId': '***', 'stage': 'build'}],
        'repository': 'demo',
    }
    assert record['jobs'][0]['employeeId'] == {'id': 42}


def test_custom_fields_before_storage(serve, tmp_path):
    """设置写回同一 YAML 并留痕；恢复显示后，历史路径仍已在落盘前被遮蔽。"""
    endpoint = '/api/admin/logs/settings'
    with serve() as client:
        assert client.put(endpoint, json={'sensitive_fields': []}).status_code == 401
        _login(client, tmp_path)
        settings = {'sensitive_fields': ['Path', 'employee_id']}
        client.put(endpoint, json=settings).raise_for_status()
        assert client.get(endpoint).json() == settings
        config = yaml.safe_load((tmp_path / 'config/gateway.yaml').read_text())
        assert config['sensitive_fields'] == settings['sensitive_fields']
        assert config['gateway_name'] == '内网通知网关'
        assert client.put(endpoint, json={'sensitive_fields': [' ']}).status_code == 422
        assert client.get('/private-location').status_code == 404
        client.put(endpoint, json={'sensitive_fields': []}).raise_for_status()
        audit = client.get('/api/admin/audit').json()
        assert (audit[0]['action'], audit[0]['actor'], audit[0]['success']) == ('log_settings', 'operator', True)
        history = client.get('/api/admin/logs/access').json()
        assert next(item for item in history if item['status'] == 404)['path'] == '***'
        for path in (tmp_path / 'logs').glob('*'):
            assert b'private-location' not in path.read_bytes()


def test_live_logs_in_browser(serve, tmp_path):
    """窄屏可分类查看，真实故障触发滚动，暂停期间保留原画面，恢复后追到最新。"""
    with serve() as client, sync_playwright() as pw:
        _login(client, tmp_path)
        browser = pw.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
        page = browser.new_page(viewport={'width': 390, 'height': 844})
        page.goto(str(client.base_url))
        page.get_by_label('管理员账号').fill(_ACCOUNT['username'])
        page.get_by_label('密码', exact=True).fill(_ACCOUNT['password'])
        page.get_by_role('button', name='登录', exact=True).click()
        page.get_by_role('link', name='日志查询').click(timeout=4000)
        stream = page.get_by_role('log')
        expect(stream.get_by_text('网关启动')).to_be_visible()
        _storage_outage(client, tmp_path)
        faults = stream.get_by_text('OperationalError')
        expect(faults).to_have_count(1)
        page.get_by_role('button', name='暂停滚动').click()
        for _ in range(16):  # 累积到超出窄屏可见高度，实际检查滚动位置。
            _storage_outage(client, tmp_path)
        page.wait_for_timeout(1500)  # 跨过一次实时刷新周期，避免刚点暂停就断言。
        expect(faults).to_have_count(1)
        page.get_by_role('button', name='恢复滚动').click()
        expect(faults).to_have_count(17)
        assert stream.evaluate('el => el.scrollTop > 0 && el.scrollHeight - el.clientHeight - el.scrollTop < 2')
        page.get_by_role('button', name='操作日志').click()
        expect(page.get_by_text('初始化网关')).to_be_visible()
        page.get_by_role('button', name='访问日志').click()
        expect(page.get_by_text('/api/login', exact=True).first).to_be_visible()
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        page.get_by_role('link', name='网关管理').click()
        expect(page.get_by_label('网关名称')).to_have_value('内网通知网关')
        browser.close()


def test_redaction_settings_in_browser(serve, tmp_path):
    """浏览器保存扩展字段，刷新后与宿主机一致，管理操作在后台可追溯。"""
    with serve() as client, sync_playwright() as pw:
        _login(client, tmp_path)
        browser = pw.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
        page = browser.new_page()
        page.goto(str(client.base_url) + '/#logs')
        page.get_by_label('管理员账号').fill(_ACCOUNT['username'])
        page.get_by_label('密码', exact=True).fill(_ACCOUNT['password'])
        page.get_by_role('button', name='登录', exact=True).click()
        fields = page.get_by_label('额外敏感字段')
        fields.fill('employee_id， phone', timeout=4000)
        page.get_by_role('button', name='保存字段').click()
        expect(page.get_by_role('status').filter(has_text='脱敏字段已保存')).to_be_visible()
        assert yaml.safe_load((tmp_path / 'config/gateway.yaml').read_text())['sensitive_fields'] == [
            'employee_id', 'phone']
        page.reload()
        expect(fields).to_have_value('employee_id, phone')
        page.get_by_role('button', name='操作日志').click()
        expect(page.get_by_text('修改日志脱敏字段')).to_be_visible()
        browser.close()


def test_retention_settings_in_browser(serve, tmp_path):
    """管理员可在日志页面调整默认留存天数，配置、表单和操作记录保持一致。"""
    with serve() as client, sync_playwright() as pw:
        _login(client, tmp_path)
        browser = pw.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
        page = browser.new_page()
        page.goto(str(client.base_url) + '/#logs')
        page.get_by_label('管理员账号').fill(_ACCOUNT['username'])
        page.get_by_label('密码', exact=True).fill(_ACCOUNT['password'])
        page.get_by_role('button', name='登录', exact=True).click()
        days = page.get_by_label('历史留存天数')
        expect(days).to_have_value('30')
        days.fill('7')
        page.get_by_role('button', name='保存留存设置').click()
        expect(page.get_by_role('status').filter(has_text='留存设置已保存')).to_be_visible()
        path = tmp_path / 'config/gateway.yaml'
        saved = yaml.safe_load(path.read_text())
        assert saved['retention_days'] == 7
        path.write_text(yaml.safe_dump(saved | {'retention_days': 0}))
        assert 'retention_days' in client.get('/api/admin/config').json()['error']
        page.reload()
        expect(days).to_have_value('7')
        path.write_text(yaml.safe_dump(saved | {'retention_days': 10}))
        page.reload()
        expect(days).to_have_value('10')
        page.get_by_role('button', name='操作日志').click()
        expect(page.get_by_text('修改历史留存期限')).to_be_visible()
        browser.close()


def test_log_categories_share_filtered_pagination_and_exports(serve, tmp_path):
    """系统、操作和访问记录统一筛选导出，旧记录也应用当前敏感字段。"""
    with serve() as client:
        _login(client, tmp_path)
        started = datetime.now(UTC).isoformat()
        for index in range(3):
            client.get(f'/health/live?token=fictional-query-{index}')
        for _ in range(2):
            client.put('/api/admin/settings', json={'gateway_name': '虚构网关'}).raise_for_status()
        client.put('/api/admin/logs/settings', json={'sensitive_fields': ['actor']}).raise_for_status()
        for path, filters, count in (
            ('logs/system', {'level': 'INFO', 'q': '网关启动'}, 1),
            ('audit', {'action': 'settings', 'q': 'settings'}, 2),
            ('logs/access', {'method': 'GET', 'q': '/health/live'}, 3),
        ):
            endpoint = f'/api/admin/{path}'
            params = filters | {'page': 1, 'page_size': 1, 'from': started if path == 'logs/access' else '2000-01-01T00:00:00Z'}
            page = client.get(endpoint, params=params).raise_for_status().json()
            assert len(page['items']) == 1 and page['has_more'] == (count > 1)
            result = client.get(endpoint + '/export', params=params).raise_for_status()
            assert len(result.json()) == count and page['items'][0] in result.json()
            assert 'fictional-query' not in result.text and 'operator' not in result.text
            csv_result = client.get(endpoint + '/export', params=params | {'format': 'csv'}).raise_for_status()
            assert len(csv_result.text.splitlines()) == count + 1
            assert 'fictional-query' not in csv_result.text and 'operator' not in csv_result.text
        assert client.get('/api/admin/audit').json()[0]['action'] == 'records.export'
        client.post('/api/admin/logout').raise_for_status()
        assert client.get('/api/admin/logs/system/export').status_code == 401


def test_log_layout_keeps_levels_and_expanded_json_readable(serve, tmp_path):
    """级别不拆字，操作和访问日志展开 JSON 时使用整张表的宽度。"""
    with serve() as client, sync_playwright() as playwright:
        _login(client, tmp_path)
        browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
        page = browser.new_page(viewport={'width': 1440, 'height': 900})
        url = str(client.base_url).rstrip('/')
        page.context.add_cookies([{'name': 'session', 'value': client.cookies['session'], 'url': url}])
        page.goto(url + '/#logs')
        level = page.get_by_role('log').get_by_text('INFO', exact=True).first
        expect(level).to_be_visible()
        issues = []
        for width in (1440, 390):
            page.set_viewport_size({'width': width, 'height': 900})
            if not level.evaluate('''el => {
                const range = document.createRange();
                range.selectNodeContents(el.lastChild);
                return range.getClientRects().length === 1;
            }'''):
                issues.append(f'{width}px: INFO 被拆成多行')
        for category, region in (('操作日志', '操作记录表'), ('访问日志', '访问日志表')):
            for width in (1440, 390):
                page.set_viewport_size({'width': width, 'height': 900})
                page.get_by_role('button', name=category, exact=True).click()
                table = page.get_by_role('region', name=region).get_by_role('table')
                disclosure = table.get_by_text('记录 JSON', exact=True).first
                disclosure.click()
                pre = table.locator('pre:visible')
                expect(pre).to_contain_text('"id"')
                expect(table.get_by_role('button', name='复制 JSON').first).to_be_visible()
                if not pre.evaluate("""el => {
                    const table = el.closest('table');
                    const cell = el.closest('td');
                    return cell.offsetWidth === table.offsetWidth &&
                        el.offsetWidth >= table.parentElement.clientWidth * 0.85;
                }"""):
                    issues.append(f'{width}px: {category} JSON 被限制在单列')
                if not table.get_by_role('columnheader', name='时间').evaluate(
                    "el => el.offsetWidth <= 12 * parseFloat(getComputedStyle(document.documentElement).fontSize)"
                ):
                    issues.append(f'{width}px: {category} 时间列占宽过大')
                if width == 390:
                    assert pre.evaluate("""el => {
                        const scroller = el.closest('.log-table');
                        scroller.scrollLeft = scroller.scrollWidth;
                        const detail = el.getBoundingClientRect(), viewport = scroller.getBoundingClientRect();
                        return detail.left >= viewport.left && detail.right <= viewport.right;
                    }""")
                disclosure.click()
                expect(pre).to_have_count(0)
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        browser.close()
        assert not issues, '\n'.join(issues)
