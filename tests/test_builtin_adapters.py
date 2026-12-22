"""验证镜像内置适配器与外置适配器的合并发现、隔离和配置校验。"""

import hmac
import json
import shutil
from pathlib import Path

import yaml

from test_sources import _ACCOUNT, _SOURCES, _login, _records

_SAMPLE = Path('examples/sources/build')
_CATALOG = _SOURCES + '/adapters'
_KEY = 'fictional-builtin-adapter-key'


def _place(root: Path, folder: str, *, adapter_id: str, code: str | None = None) -> Path:
    """在 root/sources/folder 安装虚构来源适配器，返回目录；文件写入错误透传。"""
    directory = root / 'sources' / folder
    directory.mkdir(parents=True)
    manifest = json.loads((_SAMPLE / 'manifest.json').read_bytes()) | {'id': adapter_id}
    (directory / 'manifest.json').write_text(json.dumps(manifest))
    (directory / 'adapter.py').write_text(code or (_SAMPLE / 'adapter.py').read_text())
    return directory


def _report(client, source: str, key: str = _KEY):
    """用测试密钥签名样例并上报给 source，返回响应；网络错误透传。"""
    body = (_SAMPLE / 'sample.json').read_bytes()
    signature = hmac.digest(key.encode(), body, 'sha256').hex()
    return client.post(f'/hooks/{source}', content=body,
                       headers={'X-Build-Signature': signature})


def _create(client, adapter_id: str, name: str) -> str:
    """创建并启用指定内置目录来源实例，返回实例 ID；HTTP 错误透传。"""
    response = client.post(_SOURCES, json={
        'type': adapter_id, 'name': name, 'enabled': True,
        'settings': {'site': 'qa', 'signing': _KEY},
    })
    response.raise_for_status()
    return response.json()['id']


def test_builtin_external_coexist_and_credentials(serve, tmp_path, monkeypatch):
    """无外置挂载即可发现内置适配器；外置加入后共存，两者使用同一配置与凭据校验。"""
    builtin, external = tmp_path / 'builtin', tmp_path / 'external'
    _place(builtin, 'build', adapter_id='build')
    monkeypatch.setenv('GATEWAY_BUILTIN_ADAPTERS', str(builtin))
    monkeypatch.setenv('GATEWAY_ADAPTERS', str(external))
    with serve() as client:
        _login(client, tmp_path)
        [adapter] = client.get(_CATALOG).raise_for_status().json()['adapters']
        assert adapter['id'] == 'build'
        assert client.get(_SOURCES).raise_for_status().json() == []

    _place(external, 'external-build', adapter_id='external-build')
    with serve() as client:
        client.post('/api/login', json=_ACCOUNT).raise_for_status()
        catalog = client.get(_CATALOG).raise_for_status().json()
        assert [adapter['id'] for adapter in catalog['adapters']] == ['build', 'external-build']
        assert not catalog['errors']
        one = _create(client, 'build', '内置来源')
        two = _create(client, 'external-build', '外置来源')
        for source in (one, two):
            _report(client, source).raise_for_status()
            assert client.post(f'{_SOURCES}/{source}/credentials').raise_for_status().json() == {
                'signing': _KEY}
        assert len(_records(client)) == 2
        public = client.get(_SOURCES).raise_for_status().json()
        config = (tmp_path / 'config/gateway.yaml').read_text()
        audit = client.get('/api/admin/audit').raise_for_status().text
        assert public == yaml.safe_load(config)['sources']
        assert _KEY not in config + str(public) + audit


def test_external_conflicts_never_run_and_do_not_hide_builtin(serve, tmp_path, monkeypatch):
    """外置同名 Adapter 或内置来源类型在加载代码前拒绝，其他外置项与内置项继续工作。"""
    builtin, external, marker = tmp_path / 'builtin', tmp_path / 'external', tmp_path / 'executed'
    _place(builtin, 'build', adapter_id='build')
    conflict_code = (
        'from pathlib import Path\n'
        f'Path({str(marker)!r}).touch()\n'
        "raise RuntimeError('private-conflict-value')\n"
    )
    _place(external, 'copy', adapter_id='build', code=conflict_code)
    _place(external, 'gitea-copy', adapter_id='gitea', code=conflict_code)
    _place(external, 'valid', adapter_id='valid-build')
    monkeypatch.setenv('GATEWAY_BUILTIN_ADAPTERS', str(builtin))
    monkeypatch.setenv('GATEWAY_ADAPTERS', str(external))
    with serve() as client:
        _login(client, tmp_path)
        catalog = client.get(_CATALOG).raise_for_status().json()
        assert [adapter['id'] for adapter in catalog['adapters']] == ['build', 'valid-build']
        assert '内置' in catalog['errors']['copy']
        assert '内置' in catalog['errors']['gitea-copy']
        assert 'private-conflict-value' not in str(catalog)
        assert not marker.exists()
        source = _create(client, 'build', '内置来源')
        _report(client, source).raise_for_status()
        assert len(_records(client)) == 1
        system = client.get('/api/admin/logs/system').raise_for_status().text
        assert '外置来源 copy' in system and '外置来源 gitea-copy' in system


def test_builtin_adapter_uses_config_and_credential_checks(serve, tmp_path, monkeypatch):
    """内置适配器的普通设置、凭据存在性和 YAML 修改均走与运行目录相同的校验。"""
    builtin, external = tmp_path / 'builtin', tmp_path / 'external'
    _place(builtin, 'build', adapter_id='build')
    monkeypatch.setenv('GATEWAY_BUILTIN_ADAPTERS', str(builtin))
    monkeypatch.setenv('GATEWAY_ADAPTERS', str(external))
    with serve() as client:
        _login(client, tmp_path)
        source = _create(client, 'build', '内置来源')
        config = client.get('/api/admin/config').raise_for_status().json()
        values = yaml.safe_load(config['yaml'])
        values['sources'][0]['settings'] = {'site': 'qa', 'signing': 'must-not-enter-yaml'}
        rejected = client.put('/api/admin/config', json={
            'version': config['version'], 'yaml': yaml.safe_dump(values),
        })
        assert rejected.status_code == 422 and 'must-not-enter-yaml' not in rejected.text
        client.patch(f'{_SOURCES}/{source}', json={
            'settings': {'site': 'beta', 'signing': 'fictional-rotated-key'},
        }).raise_for_status()
        assert client.post(f'{_SOURCES}/{source}/credentials').raise_for_status().json() == {
            'signing': 'fictional-rotated-key'}
