"""通过真实 HTTP 入口验证内置 Jenkins 来源适配器的认证、阶段和去重语义。"""

import base64
import json
from copy import deepcopy
from pathlib import Path

import pytest
import yaml

from test_sources import _ACCOUNT, _SOURCES, _login, _records

USER = 'jenkins-user'
PASSWORD = 'fictional-jenkins-password'
TIMESTAMP = 1730000000123
_BASE = {
    'job': {
        'name': 'demo-app', 'display_name': '示例应用', 'url': 'job/team/demo-app/',
        'build': {
            'full_url': 'https://ci.example.test/job/team/demo-app/12/',
            'number': 12, 'queue_id': 3456, 'timestamp': TIMESTAMP,
            'duration': 48210, 'phase': 'COMPLETED', 'status': 'SUCCESS',
            'url': 'job/team/demo-app/12/',
            'scm': {
                'url': 'git@example.test:team/demo-app.git', 'branch': 'origin/main',
                'commit': '0123456789abcdef0123456789abcdef01234567',
                'changes': ['src/main.py'], 'culprits': ['alice', 'bob'],
            },
            'parameters': {'BRANCH': 'main'}, 'log': 'Started by user alice\n',
            'notes': 'release=1.2.3',
            'test_summary': {
                'total': 10, 'failed': 1, 'passed': 8, 'skipped': 1,
                'failed_tests': ['tests.test_app.should_work'],
            },
            'artifacts': {'target/app.jar': {
                'archive': 'https://ci.example.test/job/team/demo-app/12/artifact/target/app.jar',
            }},
        },
    },
}


@pytest.fixture
def jenkins_adapters(tmp_path, monkeypatch):
    """让被测网关从仓库内置目录发现 Jenkins 适配器，外置目录保持为空。"""
    monkeypatch.setenv('GATEWAY_BUILTIN_ADAPTERS', str(Path(__file__).resolve().parents[1] / 'builtin-adapters'))
    monkeypatch.setenv('GATEWAY_ADAPTERS', str(tmp_path / 'external'))


def _basic(user=USER, password=PASSWORD):
    """返回虚构凭据对应的 Basic Auth 请求头值。"""
    return 'Basic ' + base64.b64encode(f'{user}:{password}'.encode()).decode()


def _post(client, source, payload=None, *, raw=None, authorization=_basic(),
          content_type='application/json;charset=UTF-8'):
    """向事件源地址提交 JSON 或原始字节，返回响应；HTTP 传输异常透传。"""
    body = raw if raw is not None else json.dumps(payload, ensure_ascii=False).encode()
    headers = {'Content-Type': content_type}
    if authorization is not None:
        headers['Authorization'] = authorization
    return client.post(f'/hooks/{source}', content=body, headers=headers)


def _create(client, *, enabled=True, password=PASSWORD):
    """创建一个 Jenkins 事件源实例，返回响应对象；HTTP 错误透传。"""
    return client.post(_SOURCES, json={
        'type': 'jenkins-notification', 'name': 'Jenkins 研发', 'enabled': enabled,
        'settings': {'username': USER, 'password': password},
    })


def _phase_payload(phase, *, status=True, timestamp=TIMESTAMP):
    """基于完整虚构报文切换阶段，可选省略构建结果。"""
    payload = deepcopy(_BASE)
    build = payload['job']['build']
    build['phase'] = phase
    build['timestamp'] = timestamp
    if not status:
        build.pop('status', None)
    return payload


def test_builtin_discovery_credentials_and_restart(serve, tmp_path, jenkins_adapters):
    """镜像内置目录直接发现 Jenkins；凭据分离、启停生效且重启保留实例。"""
    with serve() as client:
        _login(client, tmp_path)
        catalog = client.get(_SOURCES + '/adapters').raise_for_status().json()
        [adapter] = catalog['adapters']
        assert adapter['id'] == 'jenkins-notification' and adapter['name'] == 'Jenkins 通知'
        assert adapter['settings']['username']['sensitive'] is False
        assert adapter['settings']['password']['sensitive'] is True
        assert client.get(_SOURCES).raise_for_status().json() == []
        created = _create(client, enabled=False).raise_for_status().json()
        source = created['id']
        missing_password = client.post(_SOURCES, json={
            'type': 'jenkins-notification', 'name': '缺少密码', 'enabled': False,
            'settings': {'username': USER},
        })
        assert missing_password.status_code == 422
        assert _post(client, source, _BASE).status_code == 403
        client.patch(f'{_SOURCES}/{source}', json={'enabled': True}).raise_for_status()
        for authorization in (None, _basic(password='wrong-password'), 'Bearer token',
                              'Basic not-base64', _basic(password='错误密码'),
                              'Basic ' + base64.b64encode(b'no-colon').decode()):
            rejected = _post(client, source, _BASE, authorization=authorization)
            assert rejected.status_code == 401 and not _records(client)
        first = _post(client, source, _BASE)
        assert first.status_code == 202 and first.json()['duplicate'] is False
        public = client.get(_SOURCES).raise_for_status()
        config = (tmp_path / 'config/gateway.yaml').read_text()
        audit = client.get('/api/admin/audit').raise_for_status()
        versions = client.get('/api/admin/config/versions').raise_for_status().json()
        history = [client.get(f'/api/admin/config/versions/{entry["version"]}').raise_for_status().text
                   for entry in versions]
        for text in (public.text, config, audit.text, *history,
                     client.get('/api/admin/logs/system').raise_for_status().text,
                     client.get('/api/admin/config/export').raise_for_status().text):
            assert PASSWORD not in text and 'wrong-password' not in text
        assert yaml.safe_load(config)['sources'][0]['settings'] == {'username': USER}
        assert client.post(f'{_SOURCES}/{source}/credentials').raise_for_status().json() == {
            'password': PASSWORD}
    with serve() as client:
        client.post('/api/login', json=_ACCOUNT).raise_for_status()
        assert client.get(_SOURCES).raise_for_status().json()[0]['enabled'] is True
        assert _post(client, source, _BASE).raise_for_status().json() == {
            'trace_id': first.json()['trace_id'], 'duplicate': True}
        assert len(_records(client)) == 1


def test_phases_dedupe_manual_notify_and_instances(serve, tmp_path, jenkins_adapters):
    """四阶段独立，重投去重，手动新时间形成新事件，实例、文件夹和重启不误合并。"""
    with serve() as client:
        _login(client, tmp_path)
        one = _create(client).raise_for_status().json()['id']
        two = _create(client, password='fictional-second-password').raise_for_status().json()['id']
        phases = [('QUEUED', False), ('STARTED', False), ('COMPLETED', True), ('FINALIZED', True)]
        receipts = []
        for phase, has_status in phases:
            response = _post(client, one, _phase_payload(phase, status=has_status))
            assert response.status_code == 202 and response.json()['duplicate'] is False
            receipts.append(response.json()['trace_id'])
        records = _records(client)
        assert len(records) == 4 and len({r['event_id'] for r in records}) == 4
        by_trace = {r['trace_id']: r for r in records}
        for (phase, has_status), trace in zip(phases, receipts):
            event = by_trace[trace]
            assert event['type'] == f'jenkins.build.{phase.lower()}'
            assert event['actor'] is None and event['occurred_at'] == '2024-10-27T03:33:20.123+00:00'
            assert event['data']['build']['phase'] == phase
            assert event['data']['build']['status'] == ('SUCCESS' if has_status else None)
        replay = deepcopy(_BASE)
        replay['job']['build']['log'] = 'different retry log\n'
        replay['job']['build']['parameters']['REQUEST'] = 'retry-2'
        duplicate = _post(client, one, replay)
        assert duplicate.raise_for_status().json() == {'trace_id': receipts[2], 'duplicate': True}
        assert len(_records(client)) == 4
        manual = deepcopy(_BASE)
        manual['job']['build']['timestamp'] += 1000
        manual['job']['build']['notes'] = 'manual notify'
        fresh = _post(client, one, manual).raise_for_status().json()
        assert fresh['duplicate'] is False
        two_response = _post(client, two, _BASE, authorization=_basic(password='fictional-second-password'))
        assert two_response.status_code == 202 and two_response.json()['duplicate'] is False
        assert _post(client, two, _BASE).status_code == 401
        next_build = deepcopy(_BASE)
        next_build['job']['build']['number'] += 1
        assert _post(client, one, next_build).raise_for_status().json()['duplicate'] is False
        folder_a, folder_b = deepcopy(_BASE), deepcopy(_BASE)
        folder_a['job'] |= {'name': 'same', 'url': 'job/team/a/same/'}
        folder_b['job'] |= {'name': 'same', 'url': 'job/team/b/same/'}
        for payload in (folder_a, folder_b):
            _post(client, one, payload).raise_for_status()
        records = _records(client)
        assert len(records) == 9
        assert len({(r['source_id'], r['event_id']) for r in records}) == 9
    with serve() as client:
        client.post('/api/login', json=_ACCOUNT).raise_for_status()
        assert _post(client, one, _BASE).raise_for_status().json()['duplicate'] is True
        assert _post(client, two, _BASE, authorization=_basic(password='fictional-second-password')
                     ).raise_for_status().json()['duplicate'] is True


def test_invalid_reports_optional_fields_and_raw_redaction(serve, tmp_path, jenkins_adapters):
    """拒绝 XML、坏 JSON 和错误字段；可选字段保持空值，日志与参数只在脱敏原文中。"""
    with serve() as client:
        _login(client, tmp_path)
        source = _create(client).raise_for_status().json()['id']
        invalid = [
            _post(client, source, raw=b'<build><phase>COMPLETED</phase></build>'),
            _post(client, source, raw=b'{"job":'),
            _post(client, source, []),
        ]
        no_url, bad_number, bad_culprits = (deepcopy(_BASE) for _ in range(3))
        no_url['job'].pop('url')
        bad_number['job']['build']['number'] = '12'
        bad_culprits['job']['build']['scm']['culprits'] = 'alice'
        for payload in (no_url, _phase_payload('NONE'), bad_number, bad_culprits):
            invalid.append(_post(client, source, payload))
        wrong_type = _post(client, source, _BASE, content_type='text/plain')
        assert wrong_type.status_code == 422 and 'Content-Type' in wrong_type.text
        assert [response.status_code for response in invalid] == [422] * len(invalid)
        assert 'job.url' in invalid[3].text and 'job.build.phase' in invalid[4].text
        assert not _records(client)
        minimal = {'job': {'name': 'minimal', 'url': 'job/minimal/',
                           'build': {'number': 1, 'phase': 'QUEUED', 'timestamp': TIMESTAMP}}}
        receipt = _post(client, source, minimal).raise_for_status().json()
        [record] = _records(client)
        assert record['data']['job']['display_name'] is None
        assert record['data']['build']['status'] is None and record['data']['build']['notes'] is None
        assert record['data']['scm'] == {
            'url': None, 'branch': None, 'commit': None, 'changes': None, 'culprits': None}
        assert 'test_summary' not in record['data'] and 'artifacts' not in record['data']
        client.put('/api/admin/logs/settings', json={'sensitive_fields': ['log', 'parameters']}).raise_for_status()
        secret_payload = deepcopy(_BASE)
        secret_payload['job']['build']['log'] = 'private-log-token'
        secret_payload['job']['build']['parameters'] = {'TOKEN': 'private-param-token'}
        secret_payload['job']['build']['timestamp'] += 999
        private_receipt = _post(client, source, secret_payload).raise_for_status().json()
        timeline = client.get(f'/api/admin/events/{private_receipt["trace_id"]}/timeline').raise_for_status()
        assert 'private-log-token' not in timeline.text and 'private-param-token' not in timeline.text
        assert timeline.json()['parsed']['data']['build']['notes'] == 'release=1.2.3'
        assert 'log' not in timeline.json()['parsed']['data']['build']
        assert 'parameters' not in timeline.json()['parsed']['data']['build']
        assert timeline.json()['raw']['job']['build']['log'] == '***'
        assert timeline.json()['raw']['job']['build']['parameters'] == '***'
        assert receipt['duplicate'] is False
