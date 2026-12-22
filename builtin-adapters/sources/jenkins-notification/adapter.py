"""解析 jenkinsci/notification-plugin 1.18 的 HTTP JSON 上报为统一来源事件。"""

import base64
import binascii
import hashlib
import hmac
import json
from datetime import datetime, timedelta, timezone

from gateway.adapter_sdk import InvalidField, SourceEvent, SourceRequest

_PHASES = {
    'QUEUED': 'jenkins.build.queued',
    'STARTED': 'jenkins.build.started',
    'COMPLETED': 'jenkins.build.completed',
    'FINALIZED': 'jenkins.build.finalized',
}


def _reject_constant(_value):
    raise ValueError('非标准 JSON 数字')


def _payload(body: bytes) -> dict:
    try:
        value = json.loads(body.decode('utf-8'), parse_constant=_reject_constant)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise InvalidField('body') from None
    if not isinstance(value, dict):
        raise InvalidField('body')
    return value


def _authorize(request: SourceRequest) -> None:
    header = request.headers.get('authorization')
    scheme, separator, token = header.partition(' ') if header else ('', '', '')
    if scheme.lower() != 'basic' or not separator or not token.strip():
        raise PermissionError
    try:
        decoded = base64.b64decode(token.strip(), validate=True)
    except binascii.Error:
        raise PermissionError from None
    username, separator, password = decoded.partition(b':')
    if not separator:
        raise PermissionError
    # 两项都比较；使用字节，避免非 ASCII 凭据让 compare_digest 抛异常。
    valid = (hmac.compare_digest(username, request.settings['username'].encode())
             & hmac.compare_digest(password, request.settings['password'].encode()))
    if not valid:
        raise PermissionError


def _object(value, path: str) -> dict:
    if not isinstance(value, dict):
        raise InvalidField(path)
    return value


def _required_text(value, path: str) -> str:
    value = _optional_text(value, path)
    if not value or not value.strip():
        raise InvalidField(path)
    return value


def _optional_text(value, path: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise InvalidField(path)
    try:
        value.encode('utf-8')
    except UnicodeEncodeError:
        raise InvalidField(path) from None
    return value


def _required_int(value, path: str) -> int:
    if type(value) is not int:
        raise InvalidField(path)
    return value


def _optional_int(value, path: str) -> int | None:
    return None if value is None else _required_int(value, path)


def _optional_texts(value, path: str) -> list[str] | None:
    if value is None:
        return None
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise InvalidField(path)
    for item in value:
        _optional_text(item, path)
    return value


def _artifacts(value) -> dict[str, dict[str, str]] | None:
    if value is None:
        return None
    source = _object(value, 'job.build.artifacts')
    result = {}
    for name, locations in source.items():
        path = 'job.build.artifacts'
        _required_text(name, path)
        result[name] = {_required_text(location, path): _required_text(link, path)
                        for location, link in _object(locations, path).items()}
    return result


def _occurred_at(timestamp: int) -> str:
    try:
        value = datetime.fromtimestamp(timestamp // 1000, tz=timezone.utc)
        value += timedelta(milliseconds=timestamp % 1000)
    except (OverflowError, OSError, ValueError):
        raise InvalidField('job.build.timestamp') from None
    return value.isoformat(timespec='milliseconds')


def parse(request: SourceRequest) -> SourceEvent:
    """验证实例 Basic Auth 并返回 Jenkins 构建阶段事件；认证失败抛 PermissionError，报文错误抛 InvalidField。"""
    _authorize(request)
    media_type = request.headers.get('content-type', '').partition(';')[0].strip().lower()
    if media_type != 'application/json':
        raise InvalidField('Content-Type')
    payload = _payload(request.body)
    job = _object(payload.get('job'), 'job')
    job_name = _required_text(job.get('name'), 'job.name')
    job_url = _required_text(job.get('url'), 'job.url')
    display_name = _optional_text(job.get('display_name'), 'job.display_name')
    build = _object(job.get('build'), 'job.build')
    number = _required_int(build.get('number'), 'job.build.number')
    phase = _required_text(build.get('phase'), 'job.build.phase')
    if phase not in _PHASES:
        raise InvalidField('job.build.phase')
    timestamp = _required_int(build.get('timestamp'), 'job.build.timestamp')
    status = _optional_text(build.get('status'), 'job.build.status')
    scm_source = {} if build.get('scm') is None else _object(build.get('scm'), 'job.build.scm')
    scm = {
        'url': _optional_text(scm_source.get('url'), 'job.build.scm.url'),
        'branch': _optional_text(scm_source.get('branch'), 'job.build.scm.branch'),
        'commit': _optional_text(scm_source.get('commit'), 'job.build.scm.commit'),
        'changes': _optional_texts(scm_source.get('changes'), 'job.build.scm.changes'),
        'culprits': _optional_texts(scm_source.get('culprits'), 'job.build.scm.culprits'),
    }
    data = {
        'job': {'name': job_name, 'display_name': display_name, 'url': job_url},
        'build': {
            'number': number,
            'queue_id': _optional_int(build.get('queue_id'), 'job.build.queue_id'),
            'phase': phase,
            'status': status,
            'url': _optional_text(build.get('url'), 'job.build.url'),
            'full_url': _optional_text(build.get('full_url'), 'job.build.full_url'),
            'timestamp': timestamp,
            'duration': _optional_int(build.get('duration'), 'job.build.duration'),
            'notes': _optional_text(build.get('notes'), 'job.build.notes'),
        },
        'scm': scm,
    }
    if build.get('test_summary') is not None:
        summary = _object(build.get('test_summary'), 'job.build.test_summary')
        data['test_summary'] = {
            'total': _optional_int(summary.get('total'), 'job.build.test_summary.total'),
            'failed': _optional_int(summary.get('failed'), 'job.build.test_summary.failed'),
            'passed': _optional_int(summary.get('passed'), 'job.build.test_summary.passed'),
            'skipped': _optional_int(summary.get('skipped'), 'job.build.test_summary.skipped'),
            'failed_tests': _optional_texts(summary.get('failed_tests'),
                                            'job.build.test_summary.failed_tests'),
        }
    artifacts = _artifacts(build.get('artifacts'))
    if artifacts is not None:
        data['artifacts'] = artifacts
        # 原始文件名可能含斜杠和点，模板用列表遍历，无需把文件名当成字段路径。
        data['artifact_links'] = [
            {'name': name, 'location': location, 'url': url}
            for name, locations in artifacts.items() for location, url in locations.items()
        ]
    # 只用四个身份字段；重试时即使备注或日志变化，仍是同一个阶段事件。
    identity = json.dumps([job_url, number, phase, timestamp], separators=(',', ':'))
    return SourceEvent(event_id=hashlib.sha256(identity.encode('utf-8')).hexdigest(),
                       type=_PHASES[phase], occurred_at=_occurred_at(timestamp),
                       actor=None, data=data)
