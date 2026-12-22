"""经真实网关 HTTP 和本地 SMTP 套接字验证逐人投递。"""

import base64
import os
import ssl
import subprocess
import time
from contextlib import contextmanager
from email import policy
from email.parser import BytesParser
from socketserver import StreamRequestHandler, TCPServer
from threading import Thread

import pytest
import yaml
from playwright.sync_api import expect, sync_playwright

from gateway.policy.rules import evaluate
from test_sources import _ACCOUNT, _PUSH, _create as _source, _login, _push, _records

_CHANNELS = '/api/admin/channels'
_MAIL = 'test@example.test'
_PASSWORD = 'fictional-smtp-password'



def _data_line(stream):
    """读取 SMTP DATA 的一行并解转义前导点；结束标记或 EOF 返回空字节，I/O 异常透传。"""
    line = stream.readline()
    if line == b'.\r\n':
        return b''
    return line[1:] if line.startswith(b'..') else line


@contextmanager
def _mailbox(context=None, *, implicit=False, password=lambda: _PASSWORD, reject=None):
    """用可选 TLS 和当前 password 回调提供回环 SMTP；reject 可为指定邮件返回拒收码。

    产出监听端口和实际接收的信封、MIME 消息；回调或套接字错误透传。
    """
    received = []

    class Receiver(StreamRequestHandler):
        """记录每个 SMTP 事务的独立收件人与邮件数据。"""

        def setup(self):
            """在隐式 TLS 模式下，先完成握手再开邮件会话；TLS 异常透传。"""
            if implicit:
                self.request = context.wrap_socket(self.request, server_side=True)
            super().setup()

        def handle(self):
            """处理测试所需的 SMTP 命令，不向其他服务器转发；I/O 失败透传。"""
            sender, recipients = '', []
            self.wfile.write(b'220 controlled.example.test\r\n')
            secured = implicit
            authenticated = not context
            while line := self.rfile.readline():
                command, _, argument = line.rstrip(b'\r\n').partition(b' ')
                command = command.upper()
                if command == b'EHLO':
                    reply = b'250-controlled.example.test\r\n'
                    reply += b'250 STARTTLS\r\n' if context and not secured else b'250 AUTH PLAIN\r\n'
                elif command == b'STARTTLS' and context and not secured:
                    self.wfile.write(b'220 Begin TLS\r\n')
                    self.rfile.close()
                    self.wfile.close()
                    self.request = context.wrap_socket(self.request, server_side=True)
                    self.connection = self.request
                    self.rfile = self.connection.makefile('rb')
                    self.wfile = self.connection.makefile('wb', buffering=0)
                    secured = True
                    continue
                elif command == b'AUTH':
                    expected = b'\x00gateway\x00' + password().encode()
                    valid = argument.startswith(b'PLAIN ') and base64.b64decode(argument[6:]) == expected
                    authenticated = valid and secured
                    reply = b'235 Authenticated\r\n' if authenticated else b'535 Rejected\r\n'
                elif command == b'MAIL':
                    sender = argument.decode()
                    recipients = []
                    reply = b'250 OK\r\n' if authenticated else b'530 Authentication required\r\n'
                elif command == b'RCPT':
                    recipients.append(argument.decode())
                    reply = b'250 OK\r\n'
                elif command == b'DATA':
                    self.wfile.write(b'354 Send message\r\n')
                    data = b''.join(iter(lambda: _data_line(self.rfile), b''))
                    message = BytesParser(policy=policy.default).parsebytes(data)
                    code = reject(message) if reject else None
                    if code:
                        reply = f'{code} Controlled rejection\r\n'.encode()
                    else:
                        received.append((sender, recipients, message))
                        reply = b'250 Accepted\r\n'
                elif command == b'QUIT':
                    self.wfile.write(b'221 Bye\r\n')
                    return
                else:
                    reply = b'502 Unsupported\r\n'
                self.wfile.write(reply)

    with TCPServer(('127.0.0.1', 0), Receiver) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            yield server.server_address[1], received
        finally:
            server.shutdown()
            thread.join()


def _form(port, **changes):
    """生成指向受控端口的 SMTP 管理表单，可用 changes 覆盖字段；不联网。"""
    return dict(type='smtp', name='邮件', enabled=True, host='127.0.0.1', port=port,
                encryption='none', auth='none', sender='gateway@example.test') | changes


def test_explicit_smtp_target(serve, tmp_path):
    """显式测试邮箱收到一封双正文邮件，测试留痕但不产生正式任务。"""
    with _mailbox() as (port, received), serve() as client:
        _login(client, tmp_path)
        form = _form(port)
        channel = client.post(_CHANNELS, json=form).raise_for_status().json()
        for missing in ({}, {'address': 'one@example.test,two@example.test'}):
            assert client.post(f'{_CHANNELS}/test', json={'channel_id': channel['id']} | missing).status_code == 422
        assert not received
        result = client.post(f'{_CHANNELS}/test', json={'channel_id': channel['id'], 'address': _MAIL})
        assert result.raise_for_status().json()['status'] == 'success'
        [(sender, recipients, message)] = received
        assert sender.lower() == 'from:<gateway@example.test>' and [r.lower() for r in recipients] == [f'to:<{_MAIL}>']
        assert message['To'] == _MAIL and message['Cc'] is None and message['Bcc'] is None
        assert message['Subject'] == '通知网关测试消息'
        assert [part.get_content_type() for part in message.iter_parts()] == ['text/plain', 'text/html']
        assert '通知网关测试消息' in message.get_body(('plain',)).get_content()
        assert '通知网关测试消息' in message.get_body(('html',)).get_content()
        assert client.get(f'{_CHANNELS}/tests').json()[0]['status'] == 'success'
        assert client.get('/api/admin/audit').json()[0]['action'] == 'channel_test'
        assert client.get('/api/admin/deliveries').json() == []
        assert yaml.safe_load((tmp_path / 'config/gateway.yaml').read_text())['channels'] == [channel]



def test_formal_personal_mail(serve, tmp_path):
    """一条事件只投递有效人员，操作人可由固定目标或显式覆盖收到。"""
    with _mailbox() as (first, received), _mailbox() as (second, exceptions), serve() as client:
        _login(client, tmp_path)
        source = _source(client)
        mail, override = [client.post(_CHANNELS, json=_form(port)).raise_for_status().json()['id']
                          for port in (first, second)]
        people = {}
        for account, email in [('alice', 'alice@example.test'), ('bob', 'bob@example.test'),
                               ('carol', 'carol@example.test'), ('dave', None)]:
            person = client.post('/api/admin/people', json={'name': account, 'email': email,
                'accounts': [{'source_id': source, 'account': account}]}).raise_for_status().json()
            people[account] = person['id']
        template = client.post('/api/admin/templates', json={'name': '逐人提醒',
            'body': '待检查 <构建>，{{ recipient.name }}', 'subject': '提醒 {{ recipient.name }}'}).raise_for_status().json()
        base = dict(enabled=True, source_id=source, event_type='gitea.push', template_id=template['id'])
        dynamic = dict(kind='dynamic_person', field='data.head_commit.message')
        # 用 Push 已保留的文本字段模拟外部系统提供的单个账号。
        routes = [base | dict(id='dynamic', channel_ids=[mail], targets=[dynamic,
            dict(kind='dynamic_person', field='actor')]),
            base | dict(id='fixed', channel_ids=[mail], targets=[dict(kind='fixed_person', person_id=people['alice']),
                dict(kind='fixed_person', person_id=people['carol']), dict(kind='fixed_person', person_id=people['dave']),
                dict(kind='dynamic_person', field='data.repository.full_name')]),
            base | dict(id='include', channel_ids=[override],
                targets=[dict(kind='dynamic_person', field='actor', include_actor=True)])]
        client.put('/api/admin/rules', json=routes).raise_for_status()
        trace = _push(client, source, payload=_PUSH | {'head_commit': _PUSH['head_commit'] | {'message': 'bob'}}).raise_for_status().json()['trace_id']
        deadline = time.monotonic() + 5  # 等待异步投递完成。
        tasks = []
        while time.monotonic() < deadline:
            tasks = client.get('/api/admin/deliveries', params={'trace_id': trace}).raise_for_status().json()
            if len(tasks) == 4 and all(task['status'] == 'success' for task in tasks):
                break
            time.sleep(0.03)
        assert len(tasks) == 4 and all(task['status'] == 'success' for task in tasks)
        assert [str(message['To']) for _, _, message in received] == [
            'bob@example.test', 'alice@example.test', 'carol@example.test']
        assert [str(message['To']) for _, _, message in exceptions] == ['alice@example.test']
        for _, recipients, message in [*received, *exceptions]:
            name = str(message['To']).split('@')[0]
            assert [r.lower() for r in recipients] == [f'to:<{name}@example.test>']
            assert message['Subject'] == f'提醒 {name}'
            assert f'待检查 <构建>，{name}' in message.get_body(('plain',)).get_content()
            assert f'待检查 &lt;构建&gt;，{name}' in message.get_body(('html',)).get_content()
        [event] = _records(client)
        assert '已排除操作人' in event['reason'] and 'dave' in event['reason'] and '缺少邮箱' in event['reason']
        assert 'lab/game' in event['reason'] and '未映射' in event['reason']



def test_smtp_browser(serve, tmp_path):
    """在实际 Chromium 中配置服务器，显式输入收件地址并收到测试邮件。"""
    with _mailbox() as (port, received), serve() as client, sync_playwright() as playwright:
        _login(client, tmp_path)
        browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
        page = browser.new_page(viewport={'width': 390, 'height': 844})
        page.goto(str(client.base_url))
        page.get_by_label('管理员账号').fill(_ACCOUNT['username'])
        page.get_by_label('密码', exact=True).fill(_ACCOUNT['password'])
        page.get_by_role('button', name='登录', exact=True).click()
        page.get_by_role('link', name='投递渠道', exact=True).click(timeout=4000)
        page.get_by_role('button', name='新增 SMTP').click(timeout=4000)
        page.get_by_label('渠道名称').fill('构建邮件')
        page.get_by_label('SMTP 服务器').fill('127.0.0.1')
        page.get_by_label('SMTP 端口').fill(str(port))
        page.get_by_label('加密方式').select_option('none')
        page.get_by_label('发件邮箱').fill('gateway@example.test')
        page.get_by_label('启用渠道').check()
        page.get_by_role('button', name='保存渠道').click()
        send = page.get_by_role('button', name='发送测试消息')
        expect(send).to_be_disabled()
        page.get_by_label('测试目标').select_option(label=f'构建邮件 · 127.0.0.1:{port}')
        expect(send).to_be_disabled()
        page.get_by_label('测试收件邮箱').fill(_MAIL)
        assert not received
        send.click()
        expect(page.get_by_text('发送成功', exact=True)).to_be_visible()
        assert len(received) == 1 and received[0][2]['To'] == _MAIL
        [channel] = yaml.safe_load((tmp_path / 'config/gateway.yaml').read_text())['channels']
        assert channel == {'id': channel['id'], **_form(port, name='构建邮件')}
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        source = _source(client)
        person = client.post('/api/admin/people', json={'name': '研发同事', 'accounts': [], 'email': _MAIL})
        person_id = person.raise_for_status().json()['id']
        page.get_by_role('link', name='通知规则', exact=True).click()
        page.get_by_role('button', name='添加路由规则').click()
        page.get_by_label('规则标识').fill('personal')
        page.get_by_label('规则来源').select_option(source)
        page.get_by_label('事件类型', exact=True).fill('gitea.push')
        page.get_by_role('checkbox', name='构建邮件').check()
        page.get_by_role('button', name='添加固定人员').click()
        page.get_by_label('固定人员').select_option(person_id)
        page.get_by_role('button', name='添加动态人员').click()
        page.get_by_label('动态账号字段').fill('data.reviewers')
        page.get_by_label('包含操作人').check()
        page.get_by_role('button', name='完成编辑').click()
        page.get_by_role('button', name='保存所有规则').click()
        expect(page.get_by_text('路由规则已保存', exact=True)).to_be_visible()
        expected = [{'kind': 'fixed_person', 'person_id': person_id},
                    {'kind': 'dynamic_person', 'field': 'data.reviewers', 'include_actor': True}]
        assert yaml.safe_load((tmp_path / 'config/gateway.yaml').read_text())['rules'][0]['targets'] == expected
        assert client.get('/api/admin/rules').raise_for_status().json()[0]['targets'] == expected
        page.reload()
        page.get_by_role('button', name='第 1 条规则设置：').click()
        expect(page.get_by_label('固定人员')).to_have_value(person_id)
        expect(page.get_by_label('包含操作人')).to_be_checked()
        browser.close()



def _local_tls(tmp_path, monkeypatch):
    """生成 tmp_path 专用回环证书，通过 monkeypatch 仅给测试子进程设置信任；返回服务端 TLS 上下文，生成失败透传。"""
    cert, key = tmp_path / 'local-smtp.pem', tmp_path / 'local-smtp-key.pem'
    # 每次现场生成回环专用证书；不依赖真实证书或修改系统信任库。
    subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-noenc', '-days', '1',
                    '-subj', '/CN=localhost', '-addext', 'subjectAltName=IP:127.0.0.1',
                    '-keyout', str(key), '-out', str(cert)], check=True, capture_output=True)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    monkeypatch.setenv('SSL_CERT_FILE', str(cert))
    return context


@pytest.mark.parametrize('encryption', ['starttls', 'tls'])
def test_smtp_auth_tls(serve, tmp_path, monkeypatch, encryption):
    """真实 TLS 握手后才认证；错误口令不泄露，正确口令重启后仍可使用。"""
    context = _local_tls(tmp_path, monkeypatch)
    with _mailbox(context, implicit=encryption == 'tls') as (port, received):
        with serve() as client:
            _login(client, tmp_path)
            plain = _form(port, auth='password', username='gateway', password=_PASSWORD)
            assert client.post(_CHANNELS, json=plain).status_code == 422
            form = plain | {'encryption': encryption}
            channel = client.post(_CHANNELS, json=form | {'password': 'not-the-password'}).raise_for_status().json()
            channel_id = channel['id']
            address = {'channel_id': channel_id, 'address': _MAIL}
            result = client.post(f'{_CHANNELS}/test', json=address).raise_for_status().json()
            assert result['status'] == 'permanent' and not received
            public = {key: value for key, value in channel.items() if key != 'id'}
            path = f'{_CHANNELS}/{channel_id}'
            assert client.put(path, json=public | {'port': 1}).status_code == 422
            assert client.put(path, json=form).raise_for_status().json() == channel
            assert client.put(path, json=public).raise_for_status().json() == channel
            config = (tmp_path / 'config/gateway.yaml').read_text()
            assert yaml.safe_load(config)['channels'] == [channel]
            assert 'username' not in channel and 'password' not in channel
            for secret in (_PASSWORD, 'not-the-password'):
                assert secret not in config + client.get(f'{_CHANNELS}/tests').text + client.get('/api/admin/audit').text
        with serve() as client:
            client.post('/api/login', json=_ACCOUNT).raise_for_status()
            assert client.get(_CHANNELS).raise_for_status().json() == [channel]
            assert client.post(f'{_CHANNELS}/test', json=address).raise_for_status().json()['status'] == 'success'
        assert len(received) == 1 and received[0][2]['To'] == _MAIL



def test_dynamic_target_array():
    """账号数组按来源隔离；操作人的另一个账号也不能绕过默认排除。"""
    event = {'source_id': 'ci', 'type': 'build.failed', 'actor': 'alice', 'event_id': 'build:42',
             'data': {'reviewers': ['alice', 'alias', 'bob', 'bob', 'other', None]}}
    config = {'channels': [{'id': 'mail', **_form(25)}], 'people': [
        {'id': 'alice', 'name': 'Alice', 'email': 'alice@example.test', 'accounts': [
            {'source_id': 'ci', 'account': 'alice'}, {'source_id': 'ci', 'account': 'alias'}]},
        {'id': 'bob', 'name': 'Bob', 'email': 'bob@example.test',
         'accounts': [{'source_id': 'ci', 'account': 'bob'}]},
        {'id': 'other', 'name': 'Other', 'email': 'other@example.test',
         'accounts': [{'source_id': 'other-ci', 'account': 'other'}]},
    ], 'rules': [{'id': 'review', 'enabled': True, 'source_id': 'ci', 'event_type': 'build.failed',
                  'channel_ids': ['mail'], 'targets': [{'kind': 'dynamic_person', 'field': 'data.reviewers'}]}]}
    plan = evaluate(event, config)
    assert [task['address'] for task in plan['tasks']] == ['bob@example.test']
    assert 'alias：已排除操作人' in plan['reason'] and 'other：来源账号未映射' in plan['reason']
    assert '动态字段缺少可用来源账号' in plan['reason']
