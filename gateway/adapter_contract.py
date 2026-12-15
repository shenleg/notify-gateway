"""在临时离线进程中运行外置 Adapter 契约用例；不启动网关或读取运行配置。"""

import argparse
import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from socket import socket
from threading import Thread
from types import MappingProxyType
from typing import get_args

from .adapter_sdk import (
    ChannelManifest, ChannelRequest, InvalidField, SendResult, SendStatus,
    SourceEvent, SourceManifest, SourceRequest, load_adapter,
)


from .field_paths import MISSING, lookup_path, valid_rule_path, valid_template_path


class _Failure(ValueError):
    """承载只包含检查阶段、不包含样例值的失败信息。"""


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise _Failure(message)


def _settings(manifest, fixture):
    public, private = fixture['settings'], fixture['credentials']
    try:
        split = manifest.split_settings(public | private)
    except ValueError:
        raise _Failure('settings / credentials：与清单的必填项或声明不符') from None
    _require(split == (public, private) and not public.keys() & private.keys(),
             'settings / credentials：普通设置与凭据未按清单分开')
    return public | private


def _source(adapter, settings, cases):
    manifest = adapter.manifest
    try:
        example = manifest.event_data(SourceEvent.model_validate(manifest.example))
    except ValueError:
        raise _Failure('manifest.json: example 不是已声明的事件信封') from None
    covered = set()
    for index, case in enumerate(cases, 1):
        label = f'cases[{index}]'
        try:
            body = case['body'].encode()
            headers = MappingProxyType({name.lower(): value for name, value in case['headers'].items()})
            request = SourceRequest(headers, body, MappingProxyType(settings))
            try:
                event = adapter.handler(request)
            except PermissionError:
                outcome = 'signature'
            except InvalidField as exc:
                _require(case.get('field') == exc.path, '缺字段路径不符')
                outcome = 'field'
            else:
                data = manifest.event_data(event)
                _require(data == case.get('event'), '事件信封与预期不符（检查标识、类型、时间、操作人和业务数据）')
                if data == example:
                    covered.add('example')
                outcome = 'event'
            _require(outcome == case['expect'], '验签、字段错误或事件结果与预期不符')
            covered.add(outcome)
        except _Failure as exc:
            raise _Failure(f'{label}：{exc}') from None
        except (Exception, SystemExit):
            raise _Failure(f'{label}：样例或 parse 结果无效') from None
        print(f'PASS {case["name"]}')
    _require({'example', 'signature', 'field'} <= covered, 'cases：须覆盖清单示例、错误签名和缺字段')
    successful = [case for case in cases if case['expect'] == 'event']
    _require(any(a['event'] == b['event'] and (a['body'], a['headers']) != (b['body'], b['headers'])
                 for i, a in enumerate(successful) for b in successful[i + 1:]),
             'cases：缺少请求不同但事件相同的重投样例')
    events = [case['event'] for case in successful]
    _require(len({event['event_id'] for event in events}) > 1, 'cases：缺少标识不同的独立事件样例')
    # 网关在接入时补齐可信的实例标识，适配器本身不应在 SourceEvent 中提供它。
    scopes = [event | {'source_id': 'contract-source'} for event in events]
    for section, fields, valid_path in (
        ('rule_fields', manifest.rule_fields, valid_rule_path),
        ('template_variables', manifest.template_variables, valid_template_path),
    ):
        for path in fields:
            label = f'manifest.json: {section} 的字段路径 {path}'
            _require(valid_path(path), f'{label} 不符合语法')
            _require(any(lookup_path(event, path) is not MISSING for event in scopes),
                     f'{label} 不在任何成功样例中')


def _channel_attempt(adapter, settings, fixture, case):
    received = []

    class Receiver(BaseHTTPRequestHandler):
        """只接受本地夹具请求，不记录请求头或正文。"""

        def _receive(self):
            self.connection.settimeout(2)  # 错误的长度不能无限阻塞夹具。
            body = self.rfile.read(int(self.headers.get('Content-Length', '0')))
            received.append((self.command, self.path, self.headers, body))
            if case['reply'] is not None:
                self.send_response_only(case['reply'])
                for key, value in case.get('reply_headers', {}).items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(case.get('reply_body', '').encode())

        do_POST = do_PUT = do_PATCH = _receive

    def attempt(port):
        address = settings['address'].replace('{port}', str(port))
        current = MappingProxyType({key: value for key, value in settings.items() if key != 'address'})
        request = ChannelRequest(address, fixture['message'], fixture['notification_id'], fixture['delivery_id'], current)
        return adapter.handler(request)

    if case.get('connection_error') is True:
        # 保留端口但不监听，避免寻找空闲端口后被别的进程抢占。
        with socket() as endpoint:
            endpoint.bind(('127.0.0.1', 0))
            result = attempt(endpoint.getsockname()[1])
    else:
        with HTTPServer(('127.0.0.1', 0), Receiver) as receiver:
            receiver.timeout = 2  # 未发出请求时仍能给出定位，而不是无限等候。
            thread = Thread(target=receiver.handle_request, daemon=True)
            thread.start()
            try:
                result = attempt(receiver.server_port)
            finally:
                thread.join(timeout=5)
        _require(len(received) == 1, '回环接收端没有捕获 HTTP 请求')
        method, path, headers, body = received[0]
        expected = fixture['request']
        _require(method == expected.get('method', 'POST') and path == expected['path'], '请求方法或路径与预期不符')
        _require(all(headers.get(key) == value for key, value in expected['headers'].items()), '请求头与预期不符')
        matches = json.loads(body) == expected['json'] if 'json' in expected else body == expected['body'].encode()
        _require(matches, '请求正文与预期不符（检查消息和投递标识）')
    _require(type(result) is SendResult and type(result.detail) is str and type(result.status) is str
             and result.status in get_args(SendStatus) and (result.http_status is None or
                 (type(result.http_status) is int and 100 <= result.http_status <= 599)), 'send 返回非法 SendResult')
    _require((result.status, result.http_status) == (case['expect'], case.get('http_status')),
             '投递结果分类或 HTTP 状态与预期不符')


def _channel(adapter, settings, fixture):
    address = settings['address']
    _require(address.startswith('http://127.0.0.1:{port}/'), 'settings.address：只接受回环夹具地址 http://127.0.0.1:{port}/…')
    covered = set()
    for index, case in enumerate(fixture['cases'], 1):
        try:
            _channel_attempt(adapter, settings, fixture, case)
            covered.add(case['expect'])
        except _Failure as exc:
            raise _Failure(f'cases[{index}]：{exc}') from None
        except (Exception, SystemExit):
            raise _Failure(f'cases[{index}]：样例或 send 结果无效') from None
        print(f'PASS {case["name"]}')
    _require(covered == set(get_args(SendStatus)), 'cases：须覆盖五种投递结果分类')


def main() -> int:
    """读取 CLI 参数并验证一个受信目录；成功返回 0，契约不符返回 1，用法错误由 argparse 报告。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('kind', choices=('source', 'channel'))
    parser.add_argument('folder', type=Path)
    args = parser.parse_args()
    try:
        if args.kind == 'source':
            adapter, error = load_adapter(args.folder, SourceManifest, 'parse', {'gitea', 'webhook'})
        else:
            adapter, error = load_adapter(args.folder, ChannelManifest, 'send', {'webhook', 'smtp', 'nwt'})
        _require(adapter is not None, error or '找不到适配器目录')
        print(f'PASS manifest.json: {adapter.manifest.id} {adapter.manifest.version} (API {adapter.manifest.api_version})')
        fixture = json.loads((args.folder / 'contract.json').read_bytes())
        settings = _settings(adapter.manifest, fixture)
        print('PASS settings / credentials')
        if args.kind == 'source':
            _source(adapter, settings, fixture['cases'])
        else:
            _channel(adapter, settings, fixture)
    except _Failure as exc:
        print(f'FAIL {exc}', file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        print('FAIL contract.json：无法读取或样例结构无效', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
