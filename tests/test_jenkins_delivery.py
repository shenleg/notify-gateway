"""在真实网关、SMTP 和受控 Webhook 边界验证 Jenkins 规则、模板与动态目标。"""

import json
import re
import time
from copy import deepcopy
from pathlib import Path

from test_channels import _create as _channel, _receiver
from test_jenkins_source import _BASE, _create, _post, jenkins_adapters
from test_smtp import _form, _mailbox
from test_sources import _SOURCES, _login, _records

_RULES = '/api/admin/rules'
_TEMPLATES = '/api/admin/templates'
_GUIDE = Path(__file__).resolve().parents[1] / 'docs/adapters/jenkins-notification.md'


def _wait_mail(received, count, timeout=5):
    """等待受控 SMTP 收到 count 封邮件，超时抛出断言异常。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and len(received) < count:
        time.sleep(0.05)
    assert len(received) == count


def test_jenkins_rules_templates_and_dynamic_culprits(serve, tmp_path, jenkins_adapters):
    """完整字段可匹配规则和模板，提交人数组投递给动态个人，缺失映射不阻断其他人。"""
    with _mailbox() as (port, received), serve() as client:
        _login(client, tmp_path)
        source = _create(client).raise_for_status().json()['id']
        mail = client.post('/api/admin/channels', json=_form(port)).raise_for_status().json()['id']
        for account, email in (('alice', 'alice@example.test'), ('bob', 'bob@example.test')):
            client.post('/api/admin/people', json={
                'name': account, 'email': email,
                'accounts': [{'source_id': source, 'account': account}],
            }).raise_for_status()
        template = client.post(_TEMPLATES, json={
            'name': 'Jenkins 构建通知',
            'subject': 'Jenkins {{ data.job.name }} #{{ data.build.number }}',
            'body': (
                '{{ data.job.display_name }} · {{ data.job.name }} #{{ data.build.number }} '
                '{{ data.build.status | default("无结果") }}\n'
                '链接 {{ data.build.full_url }} 耗时 {{ data.build.duration }}ms 备注 {{ data.build.notes }}\n'
                '分支 {{ data.scm.branch }} 提交 {{ data.scm.commit }} 变更 '
                '{% for change in data.scm.changes %}{{ change }};{% endfor %}\n'
                '提交人 {% for culprit in data.scm.culprits %}{{ culprit }};{% endfor %}\n'
                '测试 {{ data.test_summary.failed }}/{{ data.test_summary.total }} '
                '{% for test in data.test_summary.failed_tests %}{{ test }}{% endfor %}\n'
                '产物 {% for artifact in data.artifact_links %}'
                '{{ artifact.name }}（{{ artifact.location }}）：{{ artifact.url }}{% endfor %}'
            ),
        }).raise_for_status().json()
        rule = {
            'id': 'jenkins-completed', 'enabled': True, 'source_id': source,
            'event_type': 'jenkins.build.completed',
            'conditions': {'all': [
                {'field': 'data.job.name', 'op': 'eq', 'value': 'demo-app'},
                {'field': 'data.job.url', 'op': 'eq', 'value': 'job/team/demo-app/'},
                {'field': 'data.build.number', 'op': 'gte', 'value': 12},
                {'field': 'data.build.status', 'op': 'eq', 'value': 'SUCCESS'},
                {'field': 'data.scm.branch', 'op': 'eq', 'value': 'origin/main'},
                {'field': 'data.scm.commit', 'op': 'contains', 'value': '012345'},
                {'field': 'data.scm.culprits', 'op': 'contains', 'value': 'alice'},
                {'field': 'data.build.notes', 'op': 'regex', 'value': 'release='},
                {'field': 'data.test_summary.failed', 'op': 'eq', 'value': 1},
            ]},
            'channel_ids': [mail], 'template_id': template['id'],
            'targets': [{'kind': 'dynamic_person', 'field': 'data.scm.culprits'}],
            'stop': False,
        }
        client.put(_RULES, json=[rule]).raise_for_status()
        payload = deepcopy(_BASE)
        payload['job']['build']['scm']['culprits'].append('unmapped-person')
        receipt = _post(client, source, payload).raise_for_status().json()
        _wait_mail(received, 2)
        by_recipient = {message['To']: message for _, recipients, message in received}
        assert set(by_recipient) == {'alice@example.test', 'bob@example.test'}
        assert all(len(recipients) == 1 for _, recipients, _ in received)
        for message in by_recipient.values():
            body = message.get_body(('plain',)).get_content()
            assert '示例应用 · demo-app #12 SUCCESS' in body
            assert 'https://ci.example.test/job/team/demo-app/12/' in body
            assert '耗时 48210ms 备注 release=1.2.3' in body
            assert '分支 origin/main' in body and '提交 0123456789abcdef' in body
            assert 'src/main.py' in body and 'alice' in body and 'bob' in body
            assert '测试 1/10' in body and 'tests.test_app.should_work' in body
            assert 'target/app.jar（archive）：https://ci.example.test/job/team/demo-app/12/artifact/target/app.jar' in body
        [record] = _records(client)
        assert record['actor'] is None and record['trace_id'] == receipt['trace_id']
        assert 'unmapped-person' in record['reason'] and '未映射' in record['reason']
        [suggested_body] = re.findall(r'```text\n(.*?)\n```', _GUIDE.read_text(), re.S)[1:]
        preview = client.post(_TEMPLATES + '/preview', json={
            'draft': {'body': suggested_body}, 'trace_id': receipt['trace_id'],
        }).raise_for_status().json()
        assert 'target/app.jar（archive） https://ci.example.test/' in preview['messages']['smtp']['body']

        manifest = client.get(_SOURCES + '/adapters').raise_for_status().json()['adapters'][0]
        exposed = set(manifest['rule_fields']) | set(manifest['template_variables'])
        assert all('log' not in path.split('.') and 'parameters' not in path.split('.') for path in exposed)


def test_optional_fields_and_defaults_do_not_block_webhook(serve, tmp_path, jenkins_adapters):
    """缺少 SCM、测试和产物字段时，默认模板仍生成通知，诊断保留空值原因。"""
    with _receiver() as (url, received), serve() as client:
        _login(client, tmp_path)
        source = _create(client).raise_for_status().json()['id']
        channel = _channel(client, url)
        template = client.post(_TEMPLATES, json={
            'name': 'Jenkins 缺失字段',
            'body': ('{{ data.job.name }} #{{ data.build.number }} '
                     '{{ data.build.status | default("无结果") }} '
                     '{% if data.scm.branch | default("") %}{{ data.scm.branch }}{% else %}无分支{% endif %} '
                     '{% if data.scm.culprits | default("") %}{{ data.scm.culprits | join(",") }}{% else %}无提交人{% endif %}'),
        }).raise_for_status().json()
        rule = {
            'id': 'jenkins-started', 'enabled': True, 'source_id': source,
            'event_type': 'jenkins.build.started', 'conditions': [],
            'channel_ids': [channel], 'template_id': template['id'], 'stop': False,
        }
        client.put(_RULES, json=[rule]).raise_for_status()
        payload = {'job': {'name': 'minimal', 'url': 'job/minimal/',
                           'build': {'number': 1, 'phase': 'STARTED', 'timestamp': 1730000100000}}}
        _post(client, source, payload).raise_for_status()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not received:
            time.sleep(0.05)
        assert received, json.dumps(_records(client), ensure_ascii=False)
        [(_, _, body)] = received
        assert body['message'] == 'minimal #1 无结果 无分支 无提交人'
        [record] = _records(client)
        assert record['status'] == 'matched' and record['data']['scm']['culprits'] is None
