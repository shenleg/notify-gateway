"""通过独立命令行验证离线 Adapter 契约及失败定位。"""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize(('changes', 'diagnostic'), [
    ({'api_version': 99}, '接口版本不兼容'),
    ({'requires': ['fixture_missing_module']}, '缺少依赖：fixture_missing_module'),
    ({'id': 'gitea'}, '与内置适配器冲突'),
    ({'settings': {'signing': {'label': ''}}}, 'settings.signing.label'),
])
def test_preflight_rejection(tmp_path, changes, diagnostic):
    """不兼容清单在执行代码前失败，且报告具体问题。"""
    folder = tmp_path / 'build'
    shutil.copytree(_EXAMPLES / 'sources/build', folder)
    path = folder / 'manifest.json'
    path.write_text(json.dumps(json.loads(path.read_text()) | changes))
    marker = tmp_path / 'executed'
    (folder / 'adapter.py').write_text(f'from pathlib import Path\nPath({str(marker)!r}).touch()\n')
    result = _check('source', folder)
    assert result.returncode == 1 and diagnostic in result.stderr
    assert not marker.exists()


def test_entry_must_be_a_python_file(tmp_path):
    """入口路径不是普通文件时，报告文件位置而不是继续检查调用签名。"""
    folder = tmp_path / 'build'
    folder.mkdir()
    shutil.copyfile(_EXAMPLES / 'sources/build/manifest.json', folder / 'manifest.json')
    (folder / 'adapter.py').mkdir()
    result = _check('source', folder)
    assert result.returncode == 1 and 'adapter.py 必须是 Python 源文件' in result.stderr


def test_settings_partition(tmp_path):
    """凭据不能作为普通配置通过校验，诊断不回显凭据。"""
    folder = tmp_path / 'build'
    shutil.copytree(_EXAMPLES / 'sources/build', folder)
    path = folder / 'contract.json'
    fixture = json.loads(path.read_text())
    fixture['settings']['signing'] = fixture['credentials'].pop('signing')
    path.write_text(json.dumps(fixture))
    result = _check('source', folder)
    assert result.returncode == 1 and '普通设置与凭据' in result.stderr
    assert 'fixture-only-build-key' not in result.stdout + result.stderr


_EXAMPLES = Path(__file__).resolve().parents[1] / 'examples'


def _check(kind: str, folder: Path) -> subprocess.CompletedProcess[str]:
    """执行 kind 下 folder 的契约用例并返回命令输出及退出状态；启动失败或超时透传。"""
    return subprocess.run([sys.executable, '-m', 'gateway.adapter_contract', kind, str(folder)],
                          capture_output=True, text=True, timeout=20)


def test_source_contract():
    """脱敏来源样例验签、映射、重投与独立变化均能在独立 CLI 中验证。"""
    result = _check('source', _EXAMPLES / 'sources/build')
    assert result.returncode == 0, result.stderr
    for name in ('正常事件', '错误签名', '缺少负责人', '同一事件重投', '独立事件'):
        assert f'PASS {name}' in result.stdout


def test_jenkins_source_contract():
    """内置 Jenkins 适配器的四阶段、重投、手动再次通知和字段错误可在 CLI 中独立验证。"""
    result = _check('source', Path(__file__).resolve().parents[1] / 'builtin-adapters/sources/jenkins-notification')
    assert result.returncode == 0, result.stderr
    for name in ('完整构建完成事件', '同一事件重投', '排队阶段缺少可选字段',
                 '开始阶段尚无结果', '最终完成阶段', '手动再次通知使用新时间',
                 '错误密码', 'XML 报文拒绝', '缺少作业地址', '非法构建阶段', '构建号类型错误'):
        assert f'PASS {name}' in result.stdout


@pytest.mark.parametrize(('section', 'path', 'accepted'), [
    ('rule_fields', 'data.build.name', True),
    ('template_variables', 'data.build.name', True),
    ('rule_fields', 'data.build..name', False),
    ('template_variables', 'data.build.name | upper', False),
    ('template_variables', 'occurred_at', True),
    ('template_variables', 'source_id', True),
    ('rule_fields', 'source_id', True),
])
def test_source_contract_checks_runtime_field_paths(tmp_path, section, path, accepted):
    """公开契约区分声明路径与模板指令，并识别运行时补充的事件源标识。"""
    folder = tmp_path / 'build'
    shutil.copytree(_EXAMPLES / 'sources/build', folder)
    manifest_path = folder / 'manifest.json'
    manifest = json.loads(manifest_path.read_text())
    manifest[section] = {path: '测试字段'}
    manifest_path.write_text(json.dumps(manifest))
    result = _check('source', folder)
    if accepted:
        assert result.returncode == 0, result.stderr
    else:
        assert result.returncode == 1 and section in result.stderr


def test_channel_contract():
    """渠道向受控回环接收端实际发送，且区分五种单次投递结果。"""
    result = _check('channel', _EXAMPLES / 'channels/robot')
    assert result.returncode == 0, result.stderr
    for name in ('接收成功', '业务拒绝', '永久拒绝', '暂时不可用', '结果未知', '连接失败'):
        assert f'PASS {name}' in result.stdout


def test_identical_body_is_not_a_replay_fixture(tmp_path):
    """同一输入重复跑两次不能代替包含变化请求编号的重投样例。"""
    folder = tmp_path / 'build'
    shutil.copytree(_EXAMPLES / 'sources/build', folder)
    path = folder / 'contract.json'
    fixture = json.loads(path.read_text())
    first, replay = fixture['cases'][0], fixture['cases'][3]
    replay.update(body=first['body'], headers=first['headers'])
    path.write_text(json.dumps(fixture))
    result = _check('source', folder)
    assert result.returncode == 1 and '重投样例' in result.stderr


def test_channel_reports_misclassified_response(tmp_path):
    """故意写错永久拒绝的预期分类时，报告该用例而非接受任意合法枚举。"""
    folder = tmp_path / 'robot'
    shutil.copytree(_EXAMPLES / 'channels/robot', folder)
    path = folder / 'contract.json'
    fixture = json.loads(path.read_text())
    fixture['cases'][1]['expect'] = 'success'
    path.write_text(json.dumps(fixture))
    result = _check('channel', folder)
    assert result.returncode == 1 and 'cases[2]：投递结果分类' in result.stderr
