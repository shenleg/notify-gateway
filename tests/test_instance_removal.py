"""经管理接口与浏览器验证实例删除的引用保护、凭据撤销和历史保留。"""

import os
import sqlite3
from contextlib import closing
from threading import Event

from playwright.sync_api import expect, sync_playwright

from test_channels import CHANNELS, _receiver
from test_delivery import _DELIVERIES, _MAIN, _bind, _save_push, _wait_task
from test_external_channels import mount, _form as _external_channel
from test_external_sources import install, _NEW as _EXTERNAL_SOURCE
from test_inbound import _NEW as _INBOUND_SOURCE
from test_notification_controls import _CONTROL
from test_nwt import _add as _nwt
from test_rules import _RULES, _rule
from test_smtp import _form as _smtp
from test_sources import _ACCOUNT, _SOURCES, _create, _login, _push, _records

_PEOPLE = '/api/admin/people'


def test_remove_checks_rules_people_and_write_failure(serve, tmp_path):
    """已停用的规则仍阻止删除；配置写入失败也不能撤销凭据或写成功审计。"""
    with serve() as client:
        _login(client, tmp_path)
        binding = _bind(client, 'https://receiver.example.test/hook')
        source = binding['source_id']
        path = f'{_SOURCES}/{source}'
        rule = _rule(binding, enabled=False)
        client.put(_RULES, json=[rule]).raise_for_status()
        person = {'name': '研发人员', 'email': 'person@example.test', 'accounts': [
            {'source_id': source, 'account': 'alice'}]}
        person_id = client.post(_PEOPLE, json=person).raise_for_status().json()['id']
        current = client.get('/api/admin/config').raise_for_status().json()
        blocked = client.delete(path)
        assert blocked.status_code == 409
        assert 'team' in blocked.json()['detail'] and '研发人员' in blocked.json()['detail']
        channel = client.delete(f"{CHANNELS}/{binding['channel_id']}")
        assert channel.status_code == 409 and 'team' in channel.json()['detail']
        assert client.get('/api/admin/config').json() == current
        client.put(_RULES, json=[]).raise_for_status()
        client.put(f'{_PEOPLE}/{person_id}', json=person | {'accounts': []}).raise_for_status()

        config = tmp_path / 'config'
        mode = config.stat().st_mode
        try:
            config.chmod(0o500)
            assert client.delete(path).status_code == 500
        finally:
            config.chmod(mode)
        assert _push(client, source).status_code == 202
        _records(client)
        assert all(row['action'] != 'source.delete' for row in client.get('/api/admin/audit').json())
        client.delete(path).raise_for_status()
        assert client.delete(path).status_code == 404
        assert _push(client, source).status_code == 404
        assert client.get(_PEOPLE).json()[0]['id'] == person_id


def test_remove_preserves_history_and_blocks_unfinished_delivery(serve, tmp_path):
    """暂停积压和已领取任务都不可删除；结算后保留原记录，但不能向已删除渠道补发。"""
    release = Event()
    with _receiver(status=400, release=release) as (url, received), serve() as client:
        _login(client, tmp_path)
        binding = _bind(client, url)
        source, channel = binding['source_id'], binding['channel_id']
        paths = (f'{_SOURCES}/{source}', f'{CHANNELS}/{channel}')
        _save_push(client, binding).raise_for_status()
        scope = {'scope': 'channel', 'key': channel}
        client.put(_CONTROL, json=scope | {'mode': 'paused'}).raise_for_status()
        receipt = _push(client, source, payload=_MAIN).raise_for_status().json()['trace_id']
        task = _wait_task(client, receipt, 'pending')
        client.put(_RULES, json=[]).raise_for_status()
        try:
            for path in paths:
                denied = client.delete(path)
                assert denied.status_code == 409 and '1 个未完成的投递任务' in denied.json()['detail']
            assert not received
            client.put(_CONTROL, json=scope | {'mode': 'open'}).raise_for_status()
            _wait_task(client, receipt, 'sending')
            assert client.delete(paths[1]).status_code == 409
        finally:
            release.set()
        final = _wait_task(client, receipt, 'permanent')
        assert len(final['attempts']) == 1
        for path in paths:
            client.delete(path).raise_for_status()
        timeline = client.get(f'/api/admin/events/{receipt}/timeline').raise_for_status().json()
        assert timeline['event']['source_id'] == source
        [history] = timeline['deliveries']
        assert history['attempts'] == final['attempts'] and history['status'] == 'permanent'
        assert history['resend_blocked_reason'] == 'channel_missing'
        skipped = {'queued': [], 'skipped': [{'delivery_id': task['delivery_id'], 'reason': 'channel_missing'}]}
        for selection in ({'trace_id': receipt}, {'delivery_ids': [task['delivery_id']]}):
            assert client.post(_DELIVERIES + '/resend', json=selection).raise_for_status().json() == skipped
        audit = client.get('/api/admin/audit').raise_for_status().json()
        assert {(item['action'], item['details']['instance_id']) for item in audit
                if item['action'].endswith('.delete')} == {('source.delete', source), ('channel.delete', channel)}


def test_remove_waits_for_accepted_event(serve, tmp_path):
    """已确认但未结算的事件不能因删除来源而悄悄变成未匹配。"""
    with serve() as client, closing(sqlite3.connect(tmp_path / 'data/gateway.sqlite3')) as db:
        _login(client, tmp_path)
        source = _create(client)
        db.execute('''CREATE TRIGGER hold_event BEFORE UPDATE OF processed_at ON events
                      BEGIN SELECT RAISE(ABORT, 'fixture: wait before processing'); END''')
        _push(client, source).raise_for_status()
        denied = client.delete(f'{_SOURCES}/{source}')
        assert denied.status_code == 409 and '1 个待处理事件' in denied.json()['detail']
        db.execute('DROP TRIGGER hold_event')
        assert len(_records(client)) == 1
        client.delete(f'{_SOURCES}/{source}').raise_for_status()


def test_remove_revokes_each_credential_type(serve, tmp_path, mount, install):
    """每种接入和投递类型均清理本地凭据；无管理员会话及跨站请求不能删除。"""
    mount()
    install()
    with serve() as client:
        assert client.delete(f'{_SOURCES}/unknown').status_code == 401
        assert client.delete(f'{CHANNELS}/unknown').status_code == 401
        _login(client, tmp_path)
        url = 'https://receiver.example.test'
        binding = _bind(client, url)
        nwt = _nwt(client, url)
        mail = _smtp(587, encryption='starttls', auth='password', username='gateway',
                     password='fictional-mail-password')
        smtp = client.post(CHANNELS, json=mail).raise_for_status().json()['id']
        external = client.post(CHANNELS, json=_external_channel(url)).raise_for_status().json()['id']
        sources = [client.post(_SOURCES, json=form).raise_for_status().json()['id']
                   for form in (_INBOUND_SOURCE, _EXTERNAL_SOURCE)] + [binding['source_id']]
        channels = [binding['channel_id'], nwt, smtp, external]
        assert client.delete(f'{_SOURCES}/{sources[0]}', headers={'Origin': 'https://foreign.test'}).status_code == 403
        with closing(sqlite3.connect(tmp_path / 'credentials/admin.sqlite3')) as db:
            tables = {'source_secrets': 1, 'channel_tokens': 1, 'nwt_tokens': 1,
                      'smtp_credentials': 1, 'adapter_settings': 3}
            for table, count in tables.items():
                assert db.execute(f'SELECT count(*) FROM {table}').fetchone()[0] == count
            for segment, ids in ((_SOURCES, sources), (CHANNELS, channels)):
                for instance_id in ids:
                    client.delete(f'{segment}/{instance_id}').raise_for_status()
                assert client.get(segment).raise_for_status().json() == []
            for table in tables:
                assert db.execute(f'SELECT count(*) FROM {table}').fetchone()[0] == 0


def test_remove_in_sources_and_channel_lists(serve, tmp_path):
    """窄屏下取消不会删除，确认显示引用阻断；两个渠道列表都能移除无引用实例。"""
    with serve() as client, sync_playwright() as playwright:
        _login(client, tmp_path)
        binding = _bind(client, 'https://receiver.example.test/hook')
        _nwt(client, 'https://nwt.example.test')
        client.put(_RULES, json=[_rule(binding)]).raise_for_status()
        browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
        page = browser.new_page(viewport={'width': 390, 'height': 844})
        page.goto(str(client.base_url))
        page.get_by_label('管理员账号').fill(_ACCOUNT['username'])
        page.get_by_label('密码', exact=True).fill(_ACCOUNT['password'])
        page.get_by_role('button', name='登录', exact=True).click()
        page.get_by_role('link', name='事件源', exact=True).click()
        delete_source = page.get_by_role('button', name='删除事件源：研发')
        delete_source.click()
        dialog = page.get_by_role('alertdialog', name='删除事件源？')
        dialog.get_by_role('button', name='取消').click()
        expect(delete_source).to_be_focused()
        delete_source.click()
        dialog.get_by_role('button', name='确认删除').click()
        expect(dialog.get_by_role('alert')).to_contain_text('team')
        client.put(_RULES, json=[]).raise_for_status()
        dialog.get_by_role('button', name='确认删除').click()
        expect(delete_source).to_have_count(0)

        page.get_by_role('link', name='投递渠道', exact=True).click()
        for name in ('研发', '合成内网通'):
            if name == '合成内网通':
                page.get_by_role('button', name='内网通', exact=True).click()
            remove = page.get_by_role('button', name=f'删除投递渠道：{name}')
            remove.click()
            page.get_by_role('alertdialog').get_by_role('button', name='确认删除').click()
            expect(remove).to_have_count(0)
        assert client.get(CHANNELS).raise_for_status().json() == []
        browser.close()
