"""构造逐人 MIME 邮件并执行一次 SMTP 投递，不记录远端响应或认证材料。"""

import re
import smtplib
import ssl
from email.errors import HeaderParseError
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import formatdate
from html import escape

from .delivery_result import SendResult

# 网络调用不持有数据库锁；超时也限制异常服务器拖住单个处理线程的时间。
_TIMEOUT = 5


def valid_address(value: str) -> bool:
    """判断 value 是否是纯粹的单个邮箱地址；不接受显示名、收件人列表或控制字符。"""
    if not re.fullmatch(r'[^@\s,;<>]+@[^@\s,;<>]+', value) or not value.isprintable():
        return False
    try:
        address = Address(addr_spec=value)
        return address.addr_spec == value and bool(address.username and address.domain)
    except (ValueError, HeaderParseError):
        return False


def send_once(*, channel: dict, address: str, body: str, subject: str, delivery_id: str,
              credentials: tuple[str, str] | None) -> SendResult:
    """用当前 channel 和 credentials 投递固定 address、body、subject，沿用 delivery_id。

    返回脱敏的单次结果；非法地址、邮件格式和 SMTP 错误转换为结果，不在这里重试。
    """
    sender = channel['sender']
    if not valid_address(address) or not valid_address(sender):
        return SendResult('permanent', '邮件地址无效')
    message = EmailMessage()
    try:
        message['From'] = sender
        message['To'] = address
        message['Subject'] = subject
        message['Date'] = formatdate(usegmt=True)
        # 发件人可随配置变更；稳定的投递标识不应依赖当前 SMTP 账号或发件域。
        message['Message-ID'] = f'<{delivery_id}@notify-gateway.invalid>'
        message.set_content(body, cte='quoted-printable')
        # 共享模板是纯文本；转义后才能在 HTML 邮件里安全保留事件内容和换行。
        message.add_alternative(f'<html><body><pre>{escape(body)}</pre></body></html>',
                                subtype='html', cte='quoted-printable')
    except (ValueError, HeaderParseError):
        return SendResult('permanent', '邮件格式无效')

    client = None
    sending = False
    try:
        options = {'timeout': _TIMEOUT}
        encryption = channel['encryption']
        if encryption != 'none':
            context = ssl.create_default_context()
        if encryption == 'tls':
            client = smtplib.SMTP_SSL(channel['host'], channel['port'], context=context, **options)
        else:
            client = smtplib.SMTP(channel['host'], channel['port'], **options)
            if encryption == 'starttls':
                client.starttls(context=context)
        if credentials:
            client.login(*credentials)
        sending = True
        client.send_message(message, from_addr=sender, to_addrs=[address])
        return SendResult('success', '发送成功')
    except smtplib.SMTPRecipientsRefused as exc:
        code, _ = exc.recipients.get(address, (550, b''))
        return _rejected(code)
    except smtplib.SMTPResponseException as exc:
        return _rejected(exc.smtp_code)
    except (smtplib.SMTPNotSupportedError, ssl.SSLCertVerificationError):
        return SendResult('permanent', 'SMTP 认证或加密配置不受支持')
    except smtplib.SMTPServerDisconnected:
        return SendResult('unknown', '未能确认邮件接收结果') if sending else SendResult('connection_error', '无法连接 SMTP 服务器')
    except smtplib.SMTPException:
        return SendResult('permanent', 'SMTP 协议或认证错误')
    except OSError:
        return SendResult('unknown', '未能确认邮件接收结果') if sending else SendResult('connection_error', '无法连接 SMTP 服务器')
    finally:
        # DATA 获确认后，连接关闭失败不应把成功改写为未知并触发重复发送。
        if client is not None:
            client.close()


def _rejected(code: int) -> SendResult:
    if 400 <= code < 500:
        return SendResult('temporary', f'SMTP 暂时拒绝请求（{code}）')
    return SendResult('permanent', f'SMTP 拒绝请求（{code}）')
