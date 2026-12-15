"""Gitea 28.1.0 原生 JSON Webhook：验签并转换为网关事件，不参与存储和路由。"""

import hashlib
import hmac
import json
import re
from collections.abc import Mapping
from uuid import UUID, uuid4

from fastapi import HTTPException
from pydantic import BaseModel, Field


# 只保留已知业务字段，避免把来源附带的凭据、未知嵌套对象写入事件记录。
class _Repository(BaseModel):
    id: int = Field(strict=True, gt=0)
    full_name: str = Field(pattern=r'\S')
    default_branch: str | None = None


class _Sender(BaseModel):
    login: str = Field(pattern=r'\S')


class _Commit(BaseModel):
    timestamp: str | None = None
    message: str | None = None


class _Push(BaseModel):
    repository: _Repository
    sender: _Sender
    ref: str = Field(pattern=r'^refs/(heads|tags)/\S+$')
    # Git 对象 ID 可能为 SHA-1 或 SHA-256；全零值表示引用的一端不存在。
    before: str = Field(pattern=r'^[0-9a-f]{40}([0-9a-f]{24})?$')
    after: str = Field(pattern=r'^[0-9a-f]{40}([0-9a-f]{24})?$')
    head_commit: _Commit | None = None
    commits: list[_Commit] | None = None


PR_OPENED = 'gitea.pull_request.opened'
PR_CLOSED = 'gitea.pull_request.closed'
PR_REOPENED = 'gitea.pull_request.reopened'
PR_MERGED = 'gitea.pull_request.merged'
ISSUE_OPENED = 'gitea.issue.opened'
ISSUE_CLOSED = 'gitea.issue.closed'
ISSUE_ASSIGNED = 'gitea.issue.assigned'
ISSUE_COMMENT = 'gitea.issue.comment'
PR_COMMENT = 'gitea.pull_request.comment'
REVIEW_REQUESTED = 'gitea.pull_request.review_requested'
REVIEW_REQUEST_REMOVED = 'gitea.pull_request.review_request_removed'
REVIEW_APPROVED = 'gitea.pull_request.review_approved'
REVIEW_REJECTED = 'gitea.pull_request.review_rejected'
REVIEW_COMMENT = 'gitea.pull_request.review_comment'

_REVIEW_RESULTS = {
    'pull_request_review_approved': REVIEW_APPROVED,
    'pull_request_review_rejected': REVIEW_REJECTED,
    'pull_request_review_comment': REVIEW_COMMENT,
}
_REVIEW_REQUEST = 'pull_request_review_request'


class _Item(BaseModel):
    id: int = Field(strict=True, gt=0)
    number: int = Field(strict=True, gt=0)
    title: str = Field(pattern=r'\S')
    html_url: str = Field(pattern=r'^https?://[^\s]+$')
    user: _Sender
    created_at: str | None = None
    updated_at: str | None = None
    closed_at: str | None = None


class _PullRequest(_Item):
    merged: bool | None = Field(default=None, strict=True)
    merged_at: str | None = None
    merge_commit_sha: str | None = None


class _Change(BaseModel):
    repository: _Repository
    sender: _Sender
    action: str


class _PullChange(_Change):
    pull_request: _PullRequest


class _ReviewRequest(_PullChange):
    requested_reviewer: _Sender


class _Review(BaseModel):
    type: str
    content: str = ''


class _ReviewResult(_PullChange):
    review: _Review


class _Issue(_Item):
    assignees: list[_Sender] | None = None


class _IssueChange(_Change):
    issue: _Issue


def _issue(kind: str, payload: dict) -> dict:
    change = _IssueChange(**payload)
    issue = change.issue
    # assignee 只是兼容首项；整组 assignees 是当前快照，不代表本次新增的人员。
    accounts = [user.login for user in issue.assignees or []]
    if kind == 'issues' and change.action == 'opened':
        event = _transition(change, issue, ISSUE_OPENED, issue.created_at)
    elif kind == 'issues' and change.action == 'closed':
        event = _transition(change, issue, ISSUE_CLOSED, issue.closed_at or issue.updated_at)
    elif kind == 'issue_assign' and change.action == 'assigned':
        event = _transition(change, issue, ISSUE_ASSIGNED, issue.updated_at, sorted(accounts))
    else:
        raise HTTPException(422, '不支持此 Issue 操作')
    event['data']['assignees'] = accounts
    return event


def _pull_request(payload: dict) -> dict:
    change = _PullChange(**payload)
    pr = change.pull_request
    if change.action == 'closed' and pr.merged is True:
        return _transition(change, pr, PR_MERGED, pr.merged_at, pr.merge_commit_sha)
    if change.action == 'closed' and pr.merged is False:
        return _transition(change, pr, PR_CLOSED, pr.closed_at or pr.updated_at)
    if change.action == 'opened' and not pr.merged:
        return _transition(change, pr, PR_OPENED, pr.created_at)
    if change.action == 'reopened' and not pr.merged:
        return _transition(change, pr, PR_REOPENED, pr.updated_at)
    raise HTTPException(422, '不支持此 PR 操作或合并状态不明确')


def _review_event(exact: str, payload: dict, delivery: str, body: bytes) -> dict:
    if exact == _REVIEW_REQUEST:
        change = _ReviewRequest(**payload)
        if change.action == 'review_requested':
            kind = REVIEW_REQUESTED
        elif change.action == 'review_request_removed':
            kind = REVIEW_REQUEST_REMOVED
        else:
            raise HTTPException(422, '不支持此评审请求操作')
    else:
        change = _ReviewResult(**payload)
        if change.action != 'reviewed' or change.review.type != exact:
            raise HTTPException(422, '评审结果与精确事件类型不一致')
        kind = _REVIEW_RESULTS[exact]

    data = change.model_dump() | {'author': change.pull_request.user.login}
    if kind == REVIEW_REQUESTED:
        data['reviewer'] = change.requested_reviewer.login
    # 投递 UUID 不在签名中，必须结合已验签的正文；只合并同一 HTTP 投递，不能把
    # 换 UUID 的历史重投和独立评审混为一谈。缺少有效投递 UUID 时保留该次接收。
    try:
        delivery_key = f'delivery:{UUID(delivery).hex}:{hashlib.sha256(body).hexdigest()}'
    except ValueError:
        delivery_key = f'receipt:{uuid4().hex}'
    return {'event_id': f'{kind}:{delivery_key}', 'type': kind, 'actor': change.sender.login,
            'repository': change.repository.full_name, 'occurred_at': None, 'data': data}


def _transition(change: _Change, item: _Item, kind: str, when: str | None, detail=None) -> dict:
    # 创建只发生一次。其余操作缺少变化 ID，尽量区分同一对象的多次状态循环；
    # 同人同秒且业务事实相同的操作与换 UUID 的历史重投无法可靠区分。
    identity = [change.repository.id, item.id]
    if change.action != 'opened':
        identity.extend([when, change.sender.login, detail])
    return {
        'event_id': kind + ':' + hashlib.sha256(json.dumps(identity).encode()).hexdigest(),
        'type': kind, 'actor': change.sender.login, 'repository': change.repository.full_name,
        'occurred_at': when, 'data': change.model_dump() | {'author': item.user.login},
    }


class _Comment(BaseModel):
    id: int = Field(strict=True, gt=0)
    body: str
    created_at: str | None = None
    html_url: str | None = None


class _CommentChange(_IssueChange):
    comment: _Comment
    is_pull: bool = Field(strict=True)
    pull_request: _PullRequest | None = None


# 使用零宽边界保留相邻提及，禁止从邮箱、路径或 @组织/团队截取一个个人账号。
_PERSON_MENTION = re.compile(
    r'''(?<![^\s(\[（【，、；：])@([-A-Za-z0-9_][-.A-Za-z0-9_]*?)(?=$|[\s)\]'），、；：。！？]|[:,;.?!](?=\s|$))'''
)


# 在常见 Markdown 字面片段中，@ 可能只是文档示例或链接地址。用分隔符替换，避免拼接出新提及。
_COMMENT_LITERAL = re.compile(
    r'(?ms)^ {0,3}(?P<fence>`{3,}|~{3,})[^\n]*\n.*?(?:^ {0,3}(?P=fence)[`~]*[ \t]*$|\Z)'
    r'|(?<!`)(?P<ticks>`+)(?!`).*?(?<!`)(?P=ticks)(?!`)'
    r'|(?m:^ {4}[^\n]+)|<!--.*?(?:-->|\Z)|<[^<>\n]+>|(?<=\])\([^\n)]*\)'
)


def _comment(kind: str, payload: dict) -> dict:
    change = _CommentChange(**payload)
    is_pull = kind == 'pull_request_comment'
    if change.action != 'created' or change.is_pull != is_pull or (change.pull_request is not None) != is_pull:
        raise HTTPException(422, '不支持此评论操作或评论对象与事件类型不符')
    comment = change.comment
    event_type = PR_COMMENT if is_pull else ISSUE_COMMENT
    mentions = list(dict.fromkeys(_PERSON_MENTION.findall(_COMMENT_LITERAL.sub(' ', comment.body))))
    # 评论记录 ID 在同一 Gitea 实例内稳定；正文、时间和投递 UUID 不参与去重。
    return {
        'event_id': f'{event_type}:{comment.id}', 'type': event_type,
        'actor': change.sender.login, 'repository': change.repository.full_name,
        'occurred_at': comment.created_at,
        'data': change.model_dump() | {'mentions': mentions},
    }


def parse(headers: Mapping[str, str], body: bytes, secret: str) -> dict:
    """按实例 secret 验证原始 body 和协议头，返回业务事件；认证或解析失败抛出 HTTPException。"""
    expected = hmac.digest(secret.encode(), body, 'sha256').hex()
    signature = headers.get('x-gitea-signature', '')
    if not secret or not signature.isascii() or not hmac.compare_digest(expected, signature):
        raise HTTPException(401, '验签失败')
    if headers.get('content-type', '').partition(';')[0].strip().lower() != 'application/json':
        raise HTTPException(415, '请使用 application/json')
    kind = headers.get('x-gitea-event-type')
    try:
        payload = json.loads(body)
        if kind in ('issues', 'issue_assign'):
            return _issue(kind, payload)
        if kind in ('issue_comment', 'pull_request_comment'):
            return _comment(kind, payload)
        if kind == 'pull_request':
            return _pull_request(payload)
        if kind == _REVIEW_REQUEST or kind in _REVIEW_RESULTS:
            return _review_event(kind, payload, headers.get('x-gitea-delivery', ''), body)
        if kind != 'push':
            raise HTTPException(422, '不支持此 Gitea 事件类型')
        push = _Push(**payload)
    except (ValueError, TypeError, RecursionError):
        raise HTTPException(422, 'Gitea 报文格式错误') from None

    # 原生 Push 没有独立变化 ID；历史重投会换投递 UUID。只能标识 ref 迁移，
    # 回退后再次发生完全相同的迁移与历史重投无法可靠区分。
    identity = json.dumps([push.repository.id, push.ref, push.before, push.after]).encode()
    return {
        'event_id': 'push:' + hashlib.sha256(identity).hexdigest(),
        'type': 'gitea.push', 'actor': push.sender.login,
        'repository': push.repository.full_name,
        'branch': push.ref.removeprefix('refs/heads/') if push.ref.startswith('refs/heads/') else None,
        # 提交时间可能早于推送数天，不能把它或接收时间冒充推送时间。
        'occurred_at': None,
        'data': push.model_dump(),
    }
