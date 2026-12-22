"""从当前运行发行版提供只含公开开发资料的可复现归档。"""

import hashlib
import io
import json
from functools import cache
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from fastapi import APIRouter, Request, Response

from gateway.adapter_sdk import API_VERSION

admin = APIRouter(prefix='/development')
_ROOT = Path(__file__).resolve().parents[2]
# 显式列出文件，防止把宿主数据、缓存、第三方模块或核心代码误发给下载者。
_FILES = {
    'README.md': 'docs/adapters/release/README.md',
    'AGENTS.md': 'docs/adapters/release/AGENTS.md',
    'GLOSSARY.md': 'docs/adapters/release/GLOSSARY.md',
    'docs/adapters/inbound-webhook.md': 'docs/adapters/inbound-webhook.md',
    'docs/adapters/jenkins-notification.md': 'docs/adapters/jenkins-notification.md',
    'docs/adapters/source-guide.md': 'docs/adapters/source-guide.md',
    'docs/adapters/faq.md': 'docs/adapters/faq.md',
    'docs/adapters/contract.md': 'docs/adapters/contract.md',
    'requirements.txt': 'requirements.txt',
    'gateway/adapter_sdk.py': 'gateway/adapter_sdk.py',
    'gateway/adapter_contract.py': 'gateway/adapter_contract.py',
    'gateway/field_paths.py': 'gateway/field_paths.py',
    'examples/sources/build/adapter.py': 'examples/sources/build/adapter.py',
    'examples/sources/build/manifest.json': 'examples/sources/build/manifest.json',
    'examples/sources/build/contract.json': 'examples/sources/build/contract.json',
    'examples/sources/build/sample.json': 'examples/sources/build/sample.json',
    'examples/channels/robot/adapter.py': 'examples/channels/robot/adapter.py',
    'examples/channels/robot/manifest.json': 'examples/channels/robot/manifest.json',
    'examples/channels/robot/contract.json': 'examples/channels/robot/contract.json',
    'templates/source/adapter.py': 'docs/adapters/release/templates/source/adapter.py',
    'templates/source/manifest.json': 'docs/adapters/release/templates/source/manifest.json',
    'templates/channel/adapter.py': 'docs/adapters/release/templates/channel/adapter.py',
    'templates/channel/manifest.json': 'docs/adapters/release/templates/channel/manifest.json',
}


def _add(archive: ZipFile, name: str, content: bytes) -> None:
    # 固定归档元数据，避免重启或文件时间不同导致校验值漂移。
    entry = ZipInfo(name)
    entry.external_attr = 0o100644 << 16
    archive.writestr(entry, content, compress_type=ZIP_DEFLATED)


@cache
def _release() -> tuple[dict, bytes]:
    files = {name: (_ROOT / path).read_bytes() for name, path in _FILES.items()}
    # 不使用可重打的 Docker tag；指纹绑定应用、已构建的前端和发行包，不冒充 OCI 镜像 ID。
    fingerprint = dict(files)
    runtime = [*_ROOT.glob('gateway/**/*.py'), *_ROOT.glob('web/dist/**/*'), _ROOT / 'web/index.html']
    fingerprint.update({f'./{path.relative_to(_ROOT)}': path.read_bytes() for path in runtime if path.is_file()})
    digests = {name: hashlib.sha256(content).hexdigest() for name, content in fingerprint.items()}
    version = hashlib.sha256(json.dumps(digests, sort_keys=True).encode()).hexdigest()
    manifest = {'image_version': version, 'api_version': API_VERSION}
    buffer = io.BytesIO()
    with ZipFile(buffer, 'w') as archive:
        _add(archive, 'release.json', (json.dumps(manifest, indent=2) + '\n').encode())
        for name, content in files.items():
            _add(archive, name, content)
    package = buffer.getvalue()
    docs = [('通用入站 Webhook 接入指南', 'docs/adapters/inbound-webhook.md'),
            ('Jenkins 通知接入指南', 'docs/adapters/jenkins-notification.md'),
            ('离线开发与安装', 'README.md'), ('代码助手指引', 'AGENTS.md'),
            ('来源开发指南', 'docs/adapters/source-guide.md'), ('领域术语', 'GLOSSARY.md'),
            ('常见问题', 'docs/adapters/faq.md'), ('契约测试', 'docs/adapters/contract.md'),
            ('镜像依赖', 'requirements.txt')]
    return manifest | {
        'filename': f'notify-gateway-sdk-{version}.zip',
        'sha256': hashlib.sha256(package).hexdigest(),
        'documents': [{'title': title, 'text': files[name].decode()} for title, name in docs],
    }, package


@admin.get('')
def _documents():
    return _release()[0]


@admin.get('/package')
def _download(request: Request):
    release, package = _release()
    store = request.app.state.store
    with store.transaction() as db:
        store.audit(db, request.state.actor, 'development.download', details={
            'image_version': release['image_version'], 'sha256': release['sha256'],
        })
    return Response(package, media_type='application/zip', headers={
        'Content-Disposition': f'attachment; filename="{release["filename"]}"',
        'X-Content-Type-Options': 'nosniff',
    })
