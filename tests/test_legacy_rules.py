"""验证旧推送 YAML 从真实启动及回滚入口迁入通用规则，不改变投递顺序。"""

import sqlite3
from contextlib import closing

import pytest
import yaml

from test_channels import _receiver
from test_delivery import _DELIVERIES, _MAIN, _RULES, _bind, _push_route, _wait_task
from test_sources import _ACCOUNT, _login, _push, _records

_CONFIG = '/api/admin/config'


@pytest.mark.parametrize('enabled', [True, False])
def test_legacy_rule_upgrade(serve, tmp_path, enabled):
    """先保留旧规则身份和命中顺序，升级后可重排；回滚旧快照不会复活专用入口。"""
    path = tmp_path / 'config/gateway.yaml'
    with _receiver() as (url, received):
        with serve() as client:
            _login(client, tmp_path)
            binding = _bind(client, url)
            template = client.post('/api/admin/templates', json={'name': '旧推送', 'body': '发布：{{ branch }}'})
            legacy = binding | {'enabled': enabled, 'template_id': template.raise_for_status().json()['id']}
            migrated = _push_route(legacy)
            stop = migrated | {'id': 'stop', 'enabled': True, 'stop': True}
            client.put(_RULES, json=[stop]).raise_for_status()
            old_version = client.get(_CONFIG).raise_for_status().json()['version']
        # 用升级前的落盘形状复原磁盘与配置历史，避免新版的写入入口预先迁移夹具。
        legacy_yaml = yaml.safe_dump(yaml.safe_load(path.read_text()) | {'push_rule': legacy})
        path.write_text(legacy_yaml)
        with closing(sqlite3.connect(tmp_path / 'data/gateway.sqlite3')) as db, db:
            db.execute('UPDATE config_versions SET yaml=? WHERE version=?', (legacy_yaml, old_version))
        with serve() as client:
            client.post('/api/login', json=_ACCOUNT).raise_for_status()
            current = client.get(_CONFIG).raise_for_status().json()
            assert client.get('/health/ready').raise_for_status().json()['config'] == 'ok'
            assert current['version'] == old_version + 1 and path.read_text() == current['yaml']
            assert 'push_rule' not in yaml.safe_load(current['yaml'])
            assert client.get(_RULES).raise_for_status().json() == [migrated, stop]
            trace = _push(client, legacy['source_id'], payload=_MAIN).raise_for_status().json()['trace_id']
            task = _wait_task(client, trace, 'success')
            # 相同通知仍去重，启用的旧规则优先认领；停用的旧规则不参与匹配。
            assert task['rule_id'] == ('push_rule' if enabled else 'stop')
            assert [body['message'] for _, _, body in received] == ['发布：main']

            client.put(_RULES, json=[stop, migrated | {'enabled': True}]).raise_for_status()
            second = _push(client, legacy['source_id'], payload=_MAIN | {'after': 'd' * 40})
            task = _wait_task(client, second.raise_for_status().json()['trace_id'], 'success')
            assert task['rule_id'] == 'stop' and len(client.get(_DELIVERIES).json()) == 2
            assert [row['rule_id'] for row in _records(client)[0]['rule_results']] == ['stop']

            version = client.get(_CONFIG).json()['version']
            history = client.get(f'{_CONFIG}/versions/{old_version}').raise_for_status().json()
            assert history['yaml'] == legacy_yaml
            rolled = client.post(f'{_CONFIG}/versions/{old_version}/rollback', json={'version': version})
            assert 'push_rule' not in yaml.safe_load(rolled.raise_for_status().json()['yaml'])
            assert client.get(_RULES).raise_for_status().json() == [migrated, stop]
        with serve() as client:
            client.post('/api/login', json=_ACCOUNT).raise_for_status()
            assert client.get(_CONFIG).raise_for_status().json()['version'] == version + 1
            assert client.get(_RULES).raise_for_status().json() == [migrated, stop]


@pytest.mark.parametrize('old_form', [
    {'branch': 'main'},
    {'source_id': 'removed-source', 'repository': 'lab/game', 'branch': 'main', 'channel_id': 'removed-channel'},
])
def test_unconfigured_legacy_form_is_not_a_rule(serve, tmp_path, old_form):
    """空表单或已失效的停用绑定不会生成路由，也不会让升级后配置回退。"""
    with serve() as client:
        _login(client, tmp_path)
        current = client.get(_CONFIG).raise_for_status().json()
        old = yaml.safe_load(current['yaml']) | {'push_rule': old_form | {'enabled': False}}
        changed = client.put(_CONFIG, json={'version': current['version'], 'yaml': yaml.safe_dump(old)})
        assert 'push_rule' not in yaml.safe_load(changed.raise_for_status().json()['yaml'])
        assert client.get(_RULES).raise_for_status().json() == []
