"""验证发行指纹纳入内部子包，同时开发包仍只包含公开资料。"""

import io
from zipfile import ZipFile

from gateway.runtime import development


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
