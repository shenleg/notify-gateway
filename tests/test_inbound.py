"""经真实网关和受控接收端验证内置通用入站 Webhook，不安装构建平台插件。"""

import hmac
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import yaml
from playwright.sync_api import expect, sync_playwright

from test_channels import _create as _channel, _receiver
from test_delivery import _wait_task
from test_nwt import _add as _nwt_channel, _native, _settled, _user_ack
from test_sources import _ACCOUNT, _SOURCES, _login, _records


_SAMPLE = json.loads(Path('examples/sources/build/sample.json').read_text())
_KEY = 'fictional-inbound-key'
_MAPPING = {
    'event_id': 'change_id', 'actor': 'operator', 'occurred_at': 'occurred_at',
    'type_path': 'action', 'types': {'failed': 'build.failed'},
    'fields': {'build.id': {'path': 'build.id'}, 'build.owner': {'path': 'build.owner'},
               'build.name': {'path': 'build.name', 'transform': 'upper'}, 'site': {'constant': 'qa'}},
}
_NEW = {'type': 'webhook', 'name': '构建平台', 'enabled': True, 'mapping': _MAPPING,
        'settings': {'auth': 'bearer', 'secret': _KEY}}


def _report(client, source, **changes):
    """使用 client 向 source 发送按 changes 覆盖的构建样例，返回响应；网络错误透传。"""
    return client.post('/hooks/' + source, json=_SAMPLE | changes, headers={'Authorization': 'Bearer ' + _KEY})


def test_map_nested_payload(serve, tmp_path):
    """实例身份和字段来自配置，事件只保留声明的业务数据，负责人不覆盖操作人。"""
    with serve() as client:
        _login(client, tmp_path)
        source = client.post(_SOURCES, json=_NEW).raise_for_status().json()['id']
        receipt = _report(client, source, source_id='foreign', unexpected='private-test')
        assert receipt.status_code == 202
        [event] = _records(client)
        assert event['source_id'] == source and event['event_id'] == 'change-42'
        assert event['type'] == 'build.failed' and event['actor'] == 'alice'
        assert event['occurred_at'] == '2026-12-14T09:30:00+08:00'
        assert event['data'] == {'site': 'qa', 'build': {'id': 'build-7', 'owner': 'bob', 'name': 'CLIENT'}}
        assert 'private-test' not in str(event) and event['status'] == 'unmatched'


def test_deduplicate_changes_not_requests(serve, tmp_path):
    """并发重投共享首次追踪 ID，同一构建的新变化仍有独立事件。"""
    with serve() as client:
        _login(client, tmp_path)
        source = client.post(_SOURCES, json=_NEW).raise_for_status().json()['id']

        def report(number):
            """用 number 给本次请求编号，返回回执；HTTP 失败透传。"""
            return _report(client, source, request_id=f'req-{number}').raise_for_status().json()

        with ThreadPoolExecutor(max_workers=4) as pool:
            receipts = list(pool.map(report, range(4)))
        [trace] = {row['trace_id'] for row in receipts}
        assert sum(not row['duplicate'] for row in receipts) == 1
        another = _report(client, source, change_id='change-43', request_id='req-0').raise_for_status().json()
        assert not another['duplicate'] and another['trace_id'] != trace
        assert {row['trace_id']: (row['event_id'], row['duplicates'], row['data']['build']['id'])
                for row in _records(client)} == {
                    trace: ('change-42', 3, 'build-7'), another['trace_id']: ('change-43', 0, 'build-7'),
                }


def test_mapped_fields_route_distinct_changes(serve, tmp_path):
    """联验 #7：只按负责人选择受控接收端，重投不重复通知，同一构建的新变化仍发出。"""
    with _receiver() as (owner_url, received), _receiver() as (actor_url, unexpected), serve() as client:
        _login(client, tmp_path)
        rules = '/api/admin/rules'
        available = client.get(rules)
        if available.status_code == 404:
            pytest.skip('需要 #7 通用多规则合入')
        available.raise_for_status()
        source = client.post(_SOURCES, json=_NEW).raise_for_status().json()['id']
        channels = {name: _channel(client, url, name=name) for name, url in {'alice': actor_url, 'bob': owner_url}.items()}
        client.put(rules, json=[
            {'id': f'build-{name}', 'enabled': True, 'source_id': source, 'event_type': 'build.failed',
             'conditions': [{'field': 'data.build.owner', 'op': 'eq', 'value': name}],
             'channel_ids': [channel_id]} for name, channel_id in channels.items()
        ]).raise_for_status()

        first = _report(client, source).raise_for_status().json()
        duplicate = _report(client, source, request_id='retry-2').raise_for_status().json()
        assert duplicate == {'trace_id': first['trace_id'], 'duplicate': True}
        second = _report(client, source, change_id='change-43').raise_for_status().json()
        assert not first['duplicate'] and not second['duplicate'] and first['trace_id'] != second['trace_id']
        for receipt, change in ((first, 'change-42'), (second, 'change-43')):
            task = _wait_task(client, receipt['trace_id'], 'success')
            request = next(body for path, _, body in received if path == '/receive' and body['delivery_id'] == task['delivery_id'])
            assert task['channel_id'] == channels['bob']
            assert request['message'] == task['message'] and change in request['message']
        assert len(received) == 2 and not unexpected
        assert {row['event_id']: (row['status'], row['duplicates']) for row in _records(client)} == {
            'change-42': ('matched', 1), 'change-43': ('matched', 0),
        }


def test_mapped_account_array_delivers_to_multiple_people(serve, tmp_path):
    """同一事件按数组逐人投递，每人只收到一份；空数组接收成功但不投递。"""
    with _native(lambda method, path: (200, _user_ack())) as (url, received), serve() as client:
        _login(client, tmp_path)
        mapping = _MAPPING | {'fields': {'recipients': {'path': 'to_users'}}}
        source = client.post(_SOURCES, json=_NEW | {'mapping': mapping}).raise_for_status().json()['id']
        channel = _nwt_channel(client, url, enabled=True)
        for name, account, address in [('张三', 'zhangsan', 'lan-001'), ('李四', 'lisi', 'lan-002')]:
            client.post('/api/admin/people', json={'name': name, 'lan_account': address,
                'accounts': [{'source_id': source, 'account': account}]}).raise_for_status()
        client.put('/api/admin/rules', json=[{
            'id': 'notify-recipients', 'enabled': True, 'source_id': source, 'event_type': 'build.failed',
            'channel_ids': [channel], 'targets': [{'kind': 'dynamic_person', 'field': 'data.recipients'}],
        }]).raise_for_status()

        accounts = ['zhangsan', 'lisi', 'zhangsan']
        first = _report(client, source, to_users=accounts)
        assert first.status_code == 202, first.text
        trace = first.json()['trace_id']
        tasks = _settled(client, trace, 2)
        assert {(task['target_id'], task['status']) for task in tasks} == {
            ('lan-001', 'transport_acknowledged'), ('lan-002', 'transport_acknowledged'),
        }
        assert sorted((path, body['user_id']) for _, path, _, body in received) == [
            ('/send/user', 'lan-001'), ('/send/user', 'lan-002'),
        ]

        empty = _report(client, source, change_id='change-43', to_users=[]).raise_for_status().json()
        records = {event['trace_id']: event for event in _records(client)}
        assert records[trace]['data'] == {'recipients': accounts}
        assert records[empty['trace_id']]['data'] == {'recipients': []}
        assert not client.get('/api/admin/deliveries', params={'trace_id': empty['trace_id']}).raise_for_status().json()


def test_reject_invalid_mapped_arrays(serve, tmp_path):
    """业务数组只接收非空字符串，不改变公共字段和已有标量转换的约束。"""
    with serve() as client:
        _login(client, tmp_path)
        mapping = _MAPPING | {'fields': _MAPPING['fields'] | {'recipients': {'path': 'to_users'}}}
        source = client.post(_SOURCES, json=_NEW | {'mapping': mapping}).raise_for_status().json()['id']
        for invalid in (['zhangsan', 42], ['zhangsan', {'login': 'lisi'}], [['zhangsan']], [' '], None):
            response = _report(client, source, to_users=invalid)
            assert response.status_code == 422 and 'to_users' in response.text
        for path in ('change_id', 'operator', 'occurred_at', 'action'):
            response = _report(client, source, to_users=[], **{path: [_SAMPLE[path]]})
            assert response.status_code == 422 and path in response.text
        response = _report(client, source, to_users=[], build=_SAMPLE['build'] | {'name': ['client']})
        assert response.status_code == 422 and 'build.name' in response.text
        assert not _records(client)


def test_mapped_fields_as_template_variables(serve, tmp_path):
    """联验 #8：历史事件的嵌套业务字段直接可用于模板，不混淆操作人和负责人。"""
    with serve() as client:
        _login(client, tmp_path)
        available = client.get('/api/admin/templates')
        if available.status_code == 404:
            pytest.skip('需要 #8 消息模板合入')
        available.raise_for_status()
        source = client.post(_SOURCES, json=_NEW).raise_for_status().json()['id']
        receipt = _report(client, source).raise_for_status().json()
        response = client.post('/api/admin/templates/preview', json={'trace_id': receipt['trace_id'], 'draft': {
            'body': '{{ data.build.name }}：{{ actor }} 触发，{{ data.build.owner }} 负责（{{ data.site }}）',
        }}).raise_for_status().json()
        assert response['messages']['webhook']['body'] == 'CLIENT：alice 触发，bob 负责（qa）'
        assert not client.get('/api/admin/deliveries').raise_for_status().json()


def test_mapping_validation_and_hot_reload(serve, tmp_path):
    """表单和 YAML 拒绝无效映射、路径冲突和明文凭据；手改后立即按新路径和实例凭据接收。"""
    with serve() as client:
        _login(client, tmp_path)
        for invalid in ({'settings': {'auth': 'none', 'secret': _KEY}}, {'mapping': {}},
                        {'mapping': _MAPPING | {'fields': {'a': {'path': 'x'}, 'a.b': {'path': 'y'}}}},
                        {'mapping': _MAPPING | {'fields': {'name': {'path': 'x', 'transform': 'eval'}}}},
                        {'mapping': _MAPPING | {'event_id': 'a..b'}}, {'mapping': _MAPPING | {'types': {}}}):
            response = client.post(_SOURCES, json=_NEW | invalid)
            assert response.status_code == 422 and _KEY not in response.text
        assert client.post(_SOURCES, json={k: v for k, v in _NEW.items() if k != 'mapping'}).status_code == 422
        one = client.post(_SOURCES, json=_NEW).raise_for_status().json()
        path = tmp_path / 'config/gateway.yaml'
        config = yaml.safe_load(path.read_text())
        assert config['sources'] == client.get(_SOURCES).json() == [one]
        assert _KEY not in path.read_text() + str(one)
        current = client.get('/api/admin/config').json()
        for invalid in ({'settings': _NEW['settings']}, {'mapping': _MAPPING | {'type_path': ''}},
                        {'settings': {'auth': 'unknown'}}):
            draft = config | {'sources': [one | invalid]}
            rejected = client.put('/api/admin/config', json={'version': current['version'], 'yaml': yaml.safe_dump(draft)})
            assert rejected.status_code == 422 and 'sources[0]' in rejected.text and _KEY not in rejected.text
        config['sources'][0]['mapping'] = _MAPPING | {
            'type_path': 'meta.kind', 'types': {'done': 'release.ready'}, 'event_id': 'meta.number',
            'fields': {'version': {'path': 'meta.number', 'transform': 'string'}},
        }
        path.write_text(yaml.safe_dump(config))
        _report(client, one['id'], meta={'kind': 'done', 'number': 55}).raise_for_status()
        [event] = _records(client)
        assert event['type'] == 'release.ready' and event['event_id'] == '55' and event['data'] == {'version': '55'}


def test_bearer_scheme_is_case_insensitive(serve, tmp_path):
    """标准认证方案名不区分大小写，凭据本身仍区分大小写。"""
    with serve() as client:
        _login(client, tmp_path)
        source = client.post(_SOURCES, json=_NEW).raise_for_status().json()['id']
        hook = f'/hooks/{source}'
        assert client.post(hook, json=_SAMPLE, headers={'Authorization': 'bearer ' + _KEY.upper()}).status_code == 401
        assert client.post(hook, json=_SAMPLE, headers={'Authorization': 'bearer ' + _KEY}).status_code == 202


def test_reject_non_finite_mapped_values(serve, tmp_path):
    """超出 JSON 数字表示范围的映射值可定位，不能当成网关失败或接受为正式事件。"""
    with serve() as client:
        _login(client, tmp_path)
        source = client.post(_SOURCES, json=_NEW).raise_for_status().json()['id']
        sample = json.dumps(_SAMPLE).replace('"build-7"', '1e999')
        response = client.post(f'/hooks/{source}', content=sample, headers={'Authorization': 'Bearer ' + _KEY})
        assert response.status_code == 422 and 'build.id' in response.text
        assert not _records(client)


def test_authentication_and_field_errors(serve, tmp_path):
    """切换为原文签名后不能再用令牌认证；错误定位到源路径，不记录非法事件或泄露输入。"""
    with serve() as client:
        _login(client, tmp_path)
        source = client.post(_SOURCES, json=_NEW).raise_for_status().json()['id']
        hook = '/hooks/' + source
        assert client.post(hook, content='not json').status_code == 401
        for field, changes in [('action', {'action': 'passed'}), ('change_id', {'change_id': ' '}),
                               ('operator', {'operator': None}), ('occurred_at', {'occurred_at': 'bad-date'}),
                               ('build.owner', {'build': {'id': 'only', 'name': 'private-test'}}),
                               ('build.name', {'build': _SAMPLE['build'] | {'name': ['private-test']}})]:
            response = _report(client, source, **changes)
            assert response.status_code == 422 and field in response.text and 'private-test' not in response.text
        client.patch(f'{_SOURCES}/{source}', json={'settings': {'auth': 'hmac-sha256', 'secret': 'rotated'}}).raise_for_status()
        assert _report(client, source).status_code == 401
        raw = json.dumps(_SAMPLE, indent=2).encode()
        signature = hmac.digest(b'rotated', raw, 'sha256').hex()
        headers = {'X-Webhook-Signature': signature, 'Content-Type': 'application/json'}
        assert client.post(hook, content=raw + b' ', headers=headers).status_code == 401
        assert not _records(client)
        assert client.post(hook, content=raw, headers=headers).status_code == 202
        second = client.post(_SOURCES, json=_NEW).raise_for_status().json()['id']
        assert not _report(client, second).raise_for_status().json()['duplicate']
        assert {event['source_id'] for event in _records(client)} == {source, second}
        assert 'rotated' not in client.get('/api/admin/config/export').text


def test_browser_mapping_and_tracking(serve, tmp_path):
    """窄屏下重新编辑入站名称和字段映射，原凭据仍可接收并按新映射处理事件。"""
    with serve() as client, sync_playwright() as playwright:
        _login(client, tmp_path)
        browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
        page = browser.new_page(viewport={'width': 390, 'height': 844})
        page.goto(str(client.base_url))
        page.get_by_label('管理员账号').fill(_ACCOUNT['username'])
        page.get_by_label('密码', exact=True).fill(_ACCOUNT['password'])
        page.get_by_role('button', name='登录', exact=True).click()
        page.get_by_role('link', name='事件源', exact=True).click(timeout=4000)
        region = page.get_by_role('region', name='通用入站 Webhook')
        expect(region).to_be_visible()
        region.get_by_text('新建入站实例').click()
        region.get_by_label('来源名称').fill('构建平台')
        secret = region.get_by_label('认证凭据')
        expect(secret).to_have_attribute('type', 'password')
        secret.fill(_KEY)
        region.get_by_label('业务标识路径').fill('meta.change')
        region.get_by_role('button', name='创建入站实例').click()
        card = page.get_by_role('article', name='构建平台')
        expect(card.get_by_text('已停用')).to_be_visible()
        expect(secret).to_have_value('')
        address = card.locator('.catalog-description').inner_text()
        card.get_by_role('button', name='编辑').click()
        editor = page.get_by_role('dialog', name='编辑事件源')
        expect(editor.get_by_label('实例名称')).to_have_value('构建平台')
        expect(editor.get_by_label('认证凭据', exact=True)).to_have_value('')
        editor.get_by_role('button', name='查看当前凭据').click()
        expect(editor.get_by_role('textbox', name='当前认证凭据', exact=True)).to_have_value(_KEY)
        editor.get_by_role('button', name='隐藏当前凭据').click()
        expect(editor.get_by_label('业务标识路径')).to_have_value('meta.change')
        editor.get_by_label('实例名称').fill('新版构建平台')
        editor.get_by_label('业务标识路径').fill('change_id')
        mapping = _MAPPING | {'fields': _MAPPING['fields'] | {'recipients': {'path': 'to_users'}}}
        editor.get_by_label('业务字段映射').fill(json.dumps(mapping['fields']))
        editor.get_by_role('button', name='保存事件源').click()
        card = page.get_by_role('article', name='新版构建平台')
        expect(card.get_by_text('事件源已保存')).to_be_visible()
        expect(card.get_by_text(address, exact=True)).to_be_visible()
        card.get_by_role('button', name='启用').click()
        expect(card.get_by_text('已启用')).to_be_visible()
        expect(card).to_contain_text('data.build.owner')
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        [source] = yaml.safe_load((tmp_path / 'config/gateway.yaml').read_text())['sources']
        assert source['mapping'] == mapping and source['settings'] == {'auth': 'bearer'}
        audit = client.get('/api/admin/audit').json()
        assert {'source.create', 'source.update', 'source.enable'} <= {row['action'] for row in audit}
        assert _KEY not in str(audit) + str(source) + page.content()

        # 只有通用入站来源，也能直接建立并启用规则，不需要任何 Gitea 设置。
        with _receiver() as (url, received):
            channel = _channel(client, url, name='构建通知')
            page.get_by_role('link', name='通知规则').click()
            expect(page.get_by_role('heading', name='主分支推送')).to_have_count(0)
            expect(page.get_by_label('选择规则示例')).not_to_be_visible()
            page.get_by_role('button', name='添加路由规则').click()
            rule = page.get_by_role('group', name='第 1 条规则')
            rule.get_by_label('规则标识').fill('build-failed')
            rule.get_by_label('规则来源').select_option(source['id'])
            rule.get_by_label('事件类型', exact=True).fill('build.failed')
            rule.get_by_role('checkbox', name='构建通知').check()
            rule.get_by_label('启用此规则').check()
            page.get_by_role('button', name='完成编辑').click()
            page.get_by_role('button', name='保存所有规则').click()
            expect(page.get_by_text('路由规则已保存')).to_be_visible()
            receipt = _report(client, source['id'], to_users=['zhangsan', 'lisi']).raise_for_status().json()
            task = _wait_task(client, receipt['trace_id'], 'success')
            assert task['channel_id'] == channel and received[0][2]['message'] == 'build.failed · alice · change-42'
        _records(client)
        page.get_by_role('link', name='事件记录', exact=True).click()
        page.get_by_role('button', name='查看详情：').click(timeout=4000)
        for text in ('alice', 'bob', 'build.failed', 'CLIENT', receipt['trace_id']):
            expect(page.get_by_text(text).first).to_be_visible()
        parsed = page.locator('dl pre').filter(has_text='"recipients"')
        expect(parsed).to_be_visible()
        expect(parsed).to_contain_text('"zhangsan"')
        expect(parsed).to_contain_text('"lisi"')
        browser.close()
