"""验证离线开发包的公开内容、发行指纹与接入示例。"""

import io
import json
import re
from zipfile import ZipFile

from gateway.runtime import development

from test_sources import _SOURCES, _login, _records


def test_release_fingerprint_tracks_nested_modules(monkeypatch, tmp_path):
    """修改子包实现时发行指纹变化，且内部实现不会进入下载包。"""
    for path in (*development._FILES.values(), 'web/index.html'):
        source = tmp_path / path
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text(path, encoding='utf-8')
    module = tmp_path / 'gateway/processing/worker.py'
    module.parent.mkdir()
    module.write_text('version = 1\n', encoding='utf-8')
    # 绕开进程内缓存，模拟下一次启动加载另一份发行内容。
    release = development._release.__wrapped__
    monkeypatch.setattr(development, '_ROOT', tmp_path)
    original, _ = release()
    assert release()[0]['image_version'] == original['image_version']
    module.write_text('version = 2\n', encoding='utf-8')
    updated, package = release()
    assert updated['image_version'] != original['image_version']
    with ZipFile(io.BytesIO(package)) as archive:
        assert 'gateway/processing/worker.py' not in archive.namelist()


def test_downloaded_inbound_webhook_guide(serve, tmp_path):
    """用下载包里的字段映射和请求报文接收事件，验证回执与去重。"""
    guide_path = 'docs/adapters/inbound-webhook.md'
    with serve() as client:
        _login(client, tmp_path)
        version = client.get('/api/admin/development').raise_for_status().json()
        package = client.get('/api/admin/development/package').raise_for_status().content
        with ZipFile(io.BytesIO(package)) as archive:
            guide = archive.read(guide_path).decode()
            jenkins = archive.read('docs/adapters/jenkins-notification.md').decode()
        assert version['documents'][0] == {'title': '通用入站 Webhook 接入指南', 'text': guide}
        assert {'title': 'Jenkins 通知接入指南', 'text': jenkins} in version['documents']
        types, fields, example_receipt = [json.loads(block) for block in re.findall(r'```json\n(.*?)\n```', guide, re.S)]
        body = re.search(r"<<'JSON'\n(.*?)\nJSON\n", guide, re.S).group(1).encode()
        token = 'fictional-guide-key'
        source = client.post(_SOURCES, json={
            'name': '指南示例', 'type': 'webhook', 'enabled': True,
            'settings': {'auth': 'bearer', 'secret': token},
            'mapping': {'event_id': 'event_id', 'actor': 'actor', 'occurred_at': 'occurred_at',
                        'type_path': 'type', 'types': types, 'fields': fields},
        }).raise_for_status().json()
        hook = '/hooks/' + source['id']
        headers = {'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'}
        first = client.post(hook, content=body, headers=headers)
        assert first.status_code == 202
        receipt = first.json()
        assert receipt == example_receipt | {'trace_id': receipt['trace_id']}
        repeat = client.post(hook, content=body, headers=headers)
        assert repeat.status_code == 202 and repeat.json() == receipt | {'duplicate': True}
        [record] = _records(client)
        sample = json.loads(body)
        assert record['type'] == types[sample['type']] and record['trace_id'] == receipt['trace_id']
        assert record['data'] == {'kind': sample['kind'], 'content': sample['content']}
