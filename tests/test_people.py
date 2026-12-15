"""用真实管理入口、配置文件及浏览器核对人员目录与来源账号归属。"""

import os
from concurrent.futures import ThreadPoolExecutor

import yaml
from playwright.sync_api import expect, sync_playwright

from gateway.policy.people import resolve_person
from test_sources import _ACCOUNT, _SECRET, _create, _login, _push

_PEOPLE = '/api/admin/people'


def test_directory_config(serve, tmp_path):
    """管理员可关联多个实例的账号，重启后仍与普通配置一致且不带来源密钥。"""
    with serve() as client:
        assert client.get(_PEOPLE).status_code == 401
        _login(client, tmp_path)
        assert client.get(_PEOPLE).json() == []
        one, two = _create(client), _create(client, '测试')
        person = {'name': '林然', 'lan_account': 'lan-lin', 'email': 'lin@example.test', 'accounts': [
            {'source_id': one, 'account': 'lin-dev'}, {'source_id': two, 'account': 'lin-qa'}]}
        created = client.post(_PEOPLE, json=person).raise_for_status().json()
        assert created['id'] and created == person | {'id': created['id']}
        client.put('/api/admin/settings', json={'gateway_name': '示例'}).raise_for_status()
        config = (tmp_path / 'config/gateway.yaml').read_text()
        assert yaml.safe_load(config)['people'] == [created]
        assert _SECRET not in config
    with serve() as client:
        client.post('/api/login', json=_ACCOUNT).raise_for_status()
        assert client.get(_PEOPLE).json() == [created]
        audit = client.get('/api/admin/audit').json()
        assert any(row['action'] == 'person.create' and row['actor'] == 'dev' and row['success'] for row in audit)


def test_resolve_source_account(serve, tmp_path):
    """只精确匹配实例与账号；同名、姓名和邮箱前缀不影响归属，缺一种联系方式不影响另一种。"""
    with serve() as client:
        _login(client, tmp_path)
        one, two = _create(client), _create(client, '测试')
        lin = client.post(_PEOPLE, json={
            'name': '林然', 'lan_account': 'lan-lin', 'accounts': [
                {'source_id': one, 'account': 'alice'}, {'source_id': two, 'account': 'qa'}],
        }).raise_for_status().json()
        su = client.post(_PEOPLE, json={
            'name': '林然', 'email': 'su@example.test', 'accounts': [{'source_id': two, 'account': 'alice'}],
        }).raise_for_status().json()

        def check(source_id, account):
            """通过管理入口核对实例 source_id 的 account，返回解析结果，HTTP 错误透传。"""
            return client.post(_PEOPLE + '/resolve', json={'source_id': source_id, 'account': account}
                               ).raise_for_status().json()

        assert check(one, 'alice') == check(two, 'qa') == {
            'status': 'mapped', 'person_id': lin['id'], 'name': '林然', 'lan_account': 'lan-lin', 'email': None}
        assert check(two, 'alice') == {
            'status': 'mapped', 'person_id': su['id'], 'name': '林然', 'lan_account': None, 'email': 'su@example.test'}
        for unknown in ('qa', '林然', 'su', 'lan-lin', 'Alice', 'alice '):
            assert check(one, unknown) == {'status': 'unmapped'}
        assert check(two, 'su') == {'status': 'unmapped'}


def test_update_person(serve, tmp_path):
    """替换个人账号和联系方式立即生效，解除的关联不会继续解析。"""
    with serve() as client:
        _login(client, tmp_path)
        source = _create(client)
        old = {'source_id': source, 'account': 'old'}
        kept = {'source_id': source, 'account': 'current'}
        original = client.post(_PEOPLE, json={
            'name': '小林', 'accounts': [old, kept], 'lan_account': 'old-lan',
        }).raise_for_status().json()
        changed = {'name': '林然', 'accounts': [kept], 'email': 'new@example.test'}
        client.put(f"{_PEOPLE}/{original['id']}", json=changed).raise_for_status()
        assert client.post(_PEOPLE + '/resolve', json=old).json() == {'status': 'unmapped'}
        assert client.post(_PEOPLE + '/resolve', json=kept).json() == {
            'status': 'mapped', 'person_id': original['id'], 'name': '林然',
            'lan_account': None, 'email': 'new@example.test'}
        assert client.get(_PEOPLE).json() == [changed | {'id': original['id'], 'lan_account': None}]
        assert client.get('/api/admin/audit').json()[0]['action'] == 'person.update'
        assert client.put(_PEOPLE + '/unknown', json=changed).status_code == 404


def test_ambiguous_configuration():
    """手工配置冲突与脱敏占位符不能选出收件人，也不应阻塞其他明确的目标。"""
    common = {'source_id': 'dev', 'account': 'shared'}
    config = {'people': [
        {'id': 'a', 'name': '甲', 'accounts': [common, common | {'account': '***'}], 'lan_account': 'a'},
        {'id': 'b', 'name': '乙', 'accounts': [common, common | {'account': 'bob'}], 'email': 'bob@example.test'},
    ]}
    assert resolve_person(config, 'dev', 'shared') == {'status': 'ambiguous'}
    assert resolve_person(config, 'dev', '***') == {'status': 'unmapped'}
    assert resolve_person(config, 'dev', 'bob')['email'] == 'bob@example.test'


def test_unique_source_account(serve, tmp_path):
    """并发认领、编辑抢占和同一表单重复关联均不能让一个来源账号有多个归属。"""
    with serve() as client:
        _login(client, tmp_path)
        source = _create(client)
        link = {'source_id': source, 'account': 'alice'}

        def claim(name):
            """用 name 认领相同来源账号，返回创建响应，网络错误透传。"""
            return client.post(_PEOPLE, json={'name': name, 'accounts': [link]})

        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(claim, ['甲', '乙']))
        assert sorted(row.status_code for row in responses) == [201, 409]
        [owner] = client.get(_PEOPLE).json()
        assert client.post(_PEOPLE + '/resolve', json=link).json()['person_id'] == owner['id']
        # 允许先录入人员，或解除最后一个账号；不能从别人手中直接抢占。
        other = client.post(_PEOPLE, json={'name': '丙', 'accounts': []}).raise_for_status().json()
        path = f"{_PEOPLE}/{other['id']}"
        assert client.put(path, json={'name': '丙', 'accounts': [link]}).status_code == 409
        assert client.put(path, json={'name': '丙', 'accounts': [link | {'account': 'bob'}] * 2}).status_code == 409
        assert client.get(_PEOPLE).json() == [owner, other]


def test_invalid_directory_entries(serve, tmp_path):
    """拒绝未知实例、伪账号、无效单人地址和凭据字段，失败不能污染配置。"""
    with serve() as client:
        _login(client, tmp_path)
        link = {'source_id': _create(client), 'account': 'alice'}
        valid = {'name': '小林', 'accounts': [link]}
        for change in [{'accounts': [link | {'source_id': '研发'}]},
                       {'accounts': [link | {'account': '  '}]}, {'accounts': [link | {'account': '***'}]},
                       {'name': '  '}, {'email': 'bad'}, {'email': 'a@b,c@d'}, {'lan_account': ' '},
                       {'secret': _SECRET}, {'accounts': [link | {'password': _SECRET}]}]:
            assert client.post(_PEOPLE, json=valid | change).status_code == 422
        assert client.get(_PEOPLE).json() == []
        assert _SECRET not in (tmp_path / 'config/gateway.yaml').read_text()


def test_directory_in_browser(serve, tmp_path):
    """实收两实例同名操作人的签名事件，按追踪 ID 核对、新增、编辑并检查日志。"""
    with serve() as client, sync_playwright() as playwright:
        _login(client, tmp_path)
        one, two = _create(client), _create(client, '测试')
        trace = _push(client, one).raise_for_status().json()['trace_id']
        other = _push(client, two).raise_for_status().json()['trace_id']
        browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
        page = browser.new_page(viewport={'width': 390, 'height': 844})
        page.goto(str(client.base_url))
        page.get_by_label('管理员账号').fill(_ACCOUNT['username'])
        page.get_by_label('密码', exact=True).fill(_ACCOUNT['password'])
        page.get_by_role('button', name='登录', exact=True).click()
        page.get_by_role('link', name='人员目录').click(timeout=4000)
        history = page.get_by_label('历史事件', exact=True)
        history.select_option(trace)
        check = page.get_by_role('button', name='核对归属')
        check.click()
        result = page.get_by_role('status').filter(has_text='追踪 ID：')
        expect(result).to_contain_text('未关联人员')
        expect(result).to_contain_text(trace)
        page.get_by_role('button', name='关联新人员').click()
        expect(page.get_by_label('事件源实例 1')).to_have_value(one)
        expect(page.get_by_label('来源账号 1')).to_have_value('alice')
        page.get_by_label('姓名').fill('林然')
        page.get_by_label('内网通账号').fill('lan-lin')
        page.get_by_role('button', name='添加来源账号').click()
        page.get_by_label('事件源实例 2').select_option(two)
        page.get_by_label('来源账号 2').fill('qa')
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        page.get_by_role('button', name='保存人员').click()
        expect(result).to_contain_text('林然')
        expect(result).to_contain_text('缺少邮箱')
        expect(result).to_contain_text('lan-lin')
        page.get_by_role('button', name='编辑', exact=True).click()
        page.get_by_label('邮箱').fill('lin@example.test')
        page.get_by_role('button', name='保存人员').click()
        expect(result).to_contain_text('lin@example.test')
        [person] = yaml.safe_load((tmp_path / 'config/gateway.yaml').read_text())['people']
        assert person['email'] == 'lin@example.test' and person['lan_account'] == 'lan-lin'
        assert person['accounts'] == [{'source_id': one, 'account': 'alice'}, {'source_id': two, 'account': 'qa'}]
        history.select_option(other)
        check.click()
        expect(result).to_contain_text('未关联人员')
        expect(result).to_contain_text(other)
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        page.get_by_role('link', name='网关管理').click()
        for action in ['新增人员', '修改人员']:
            expect(page.get_by_text(action, exact=True)).to_be_visible()
        browser.close()
