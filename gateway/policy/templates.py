"""管理内置中文模板和配置中的自定义版本。"""

from dataclasses import dataclass
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, ValidationError

from gateway.delivery import channels
from gateway.processing import events
from gateway.records.logs import redact
from gateway.runtime.config_schema import ConfigError
from . import gitea_examples, template_text
from .template_text import TemplateError

admin = APIRouter(prefix='/templates')

# 只把副本保存到配置；内置模板更新不应改写管理员已经定稿的正文。
_BUILTINS = [
    {'id': 'gitea-push', 'name': '代码推送', 'event_type': 'gitea.push', 'body': (
        '{{ actor }} 向 {{ repository }} 的 {{ branch }} 分支推送了代码'
        '{% if data.head_commit.message | default("") %}\n{{ data.head_commit.message }}{% endif %}'),
     'subject': '{{ repository }} · 分支推送',
     'rule_example': {'conditions': {'all': [
         {'field': 'repository', 'op': 'eq', 'value': '组织名/仓库名'},
         {'field': 'branch', 'op': 'eq', 'value': 'main'},
     ]}}},
    {'id': 'gitea-pr', 'name': '合并请求', 'body': '{{ actor }} 更新了 {{ repository }} 的合并请求：{{ data.pull_request.title }}'},
    {'id': 'gitea-issue', 'name': 'Issue 变更', 'body': '{{ actor }} 更新了 {{ repository }} 的 Issue：{{ data.issue.title }}'},
    {'id': 'gitea-review', 'name': '代码评审', 'body': '{{ actor }} 更新了评审：{{ data.pull_request.title }}\n{{ data.review.content | default("") }}'},
    {'id': 'gitea-comment', 'name': '评论提醒', 'body': '{{ actor }} 在 {{ repository }} 中评论：{{ data.comment.body }}'},
    {'id': 'event-summary', 'name': '通用事件摘要',
     'body': '{{ type }} · {{ actor | default("未知操作人") }} · {{ event_id }}'},
    *gitea_examples.template_examples(),
]

# 正文上限容纳多段通知，限制每次预览和配置校验的解析开销。
_Body = Annotated[str, Field(max_length=16384, pattern=r'\S')]
_Channel = Literal['webhook', 'smtp', 'lan']


class _Draft(BaseModel, extra='forbid'):
    body: _Body
    overrides: dict[_Channel, _Body] = {}
    subject: str = Field(default='', max_length=512)  # 限制单行主题模板，避免误贴正文。


class _Form(_Draft):
    name: str = Field(max_length=64, pattern=r'\S')


class _Template(_Form):
    id: str = Field(pattern=r'^[a-zA-Z0-9_-]+$', max_length=128)


def _validate_draft(draft):
    template_text.parse(draft.body, '通用正文')
    for kind, text in draft.overrides.items():
        template_text.parse(text, _LABELS[kind])
    template_text.parse(draft.subject, '邮件主题')
    _check_subject(draft.subject)


def _check_subject(value):
    # 来源字段也可能包含换行，邮件头须在替换之后再次检查。
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise TemplateError('邮件主题不能含换行或控制字符')


def validate_config(items: list) -> None:
    """校验自定义模板 items；无返回值，格式或标识冲突时抛出 ValueError。"""
    if not isinstance(items, list):
        raise ConfigError('必须填写模板列表')
    seen = {item['id'] for item in _BUILTINS}
    for index, item in enumerate(items):
        try:
            template = _Template.model_validate(item)
        except ValidationError as exc:
            field = next(iter(exc.errors(include_input=False)[0]['loc']), None)
            # 只回显已知字段名，未知键可能是误填在模板分区的凭据。
            path = f'[{index}]' + (f'.{field}' if field in _Template.model_fields else '')
            raise ConfigError(f'{path}：模板字段类型或内容不合法') from None
        if template.id in seen:
            raise ConfigError(f'[{index}].id：模板标识重复或与内置模板冲突')
        seen.add(template.id)
        try:
            _validate_draft(template)
        except TemplateError as exc:
            raise ConfigError(f'[{index}]：{exc}') from None


@admin.get('')
def _list(request: Request):
    items = request.app.state.store.read_config().get('templates', [])
    return [item | {'builtin': True} for item in _BUILTINS] + [item | {'builtin': False} for item in items]


@admin.post('', status_code=201)
def _create(request: Request, form: _Form):
    return _save(request, form, None)


@admin.put('/{template_id}')
def _update(request: Request, template_id: str, form: _Form):
    return _save(request, form, template_id)


def _save(request, form, template_id):
    store = request.app.state.store
    with store.transaction() as db:
        config = store.read_config()
        items = config.setdefault('templates', [])
        item = {'id': template_id or uuid4().hex, **form.model_dump()}
        if template_id:
            if any(t['id'] == template_id for t in _BUILTINS):
                raise HTTPException(422, '内置模板只读，请另存为副本')
            index = next((i for i, t in enumerate(items) if t['id'] == template_id), None)
            if index is None:
                raise HTTPException(404, '自定义模板不存在')
            items[index] = item
        else:
            items.append(item)
        store.audit(db, request.state.actor, 'template.update' if template_id else 'template.create')
        store.write_config(config)
    return item | {'builtin': False}


@dataclass(frozen=True)
class Message:
    """按最终正文 body 和邮件主题 subject 比较、去重；不含模板引用，构造时不做校验。"""

    body: str
    subject: str | None = None


_LABELS = {'webhook': 'Webhook 正文', 'smtp': '邮件正文', 'lan': '内网通正文'}


def resolve(config: dict, template_id: str) -> dict:
    """从 config 按 template_id 读取模板；缺失抛出 TemplateError。"""
    for item in [*_BUILTINS, *config.get('templates', [])]:
        if item['id'] == template_id:
            return item
    raise TemplateError('引用的消息模板不存在')


def render_message(event: dict, config: dict, template_id: str | None, channel_type: str) -> Message:
    """渲染脱敏 event 的指定渠道内容；未指定引用时按事件类型选模板，渲染失败抛出 TemplateError。"""
    key = template_id or ('gitea-push' if event.get('type') == 'gitea.push' else 'event-summary')
    return _render(event, resolve(config, key), channel_type)


def _render(event, template, channel_type):
    override = template.get('overrides', {}).get(channel_type)
    body = template_text.render(override or template['body'], event,
                                _LABELS[channel_type] if override else '通用正文')
    if channel_type == 'smtp':
        subject = template_text.render(template.get('subject') or '事件通知', event, '邮件主题')
        _check_subject(subject)
        return Message(body, subject)
    return Message(body)


_SAMPLE = {'actor': 'alice', 'source_id': 'demo', 'occurred_at': None}
_PR = {'title': '整理关卡资源'}
_SAMPLES = {
    'gitea-push': _SAMPLE | {
        'type': 'gitea.push', 'event_id': 'push:sample', 'repository': 'lab/game', 'branch': 'main',
        'data': {'head_commit': {'message': '修复启动', 'timestamp': '2026-12-10T12:00:00+08:00'},
                 'commits': [{'message': '添加测试'}, {'message': '修复启动'}]},
    },
    'gitea-pr': _SAMPLE | {
        'type': 'gitea.pull_request.opened', 'event_id': 'pr:sample', 'repository': 'lab/game',
        'data': {'pull_request': _PR},
    },
    'gitea-issue': _SAMPLE | {
        'type': 'gitea.issue.opened', 'event_id': 'issue:sample', 'repository': 'lab/game',
        'data': {'issue': {'title': '启动时缺少提示'}},
    },
    'gitea-review': _SAMPLE | {
        'type': 'gitea.pull_request.review_approved', 'event_id': 'review:sample', 'repository': 'lab/game',
        'data': {'pull_request': _PR, 'review': {'content': '可合并'}},
    },
    'gitea-comment': _SAMPLE | {
        'type': 'gitea.issue.comment', 'event_id': 'comment:sample', 'repository': 'lab/game',
        'data': {'comment': {'body': '请核对日志'}},
    },
    'event-summary': _SAMPLE | {'type': 'build.failed', 'event_id': 'build:42', 'data': {'build': 42}},
}


for _item in _BUILTINS:
    if (_kind := _item.get('event_type')) and _item['id'] not in _SAMPLES:
        _object = 'pull_request' if _kind.startswith('gitea.pull_request.') else 'issue'
        _example = {'number': 9, 'title': '修复存档',
                    'html_url': f"https://git.example/lab/game/{'pulls' if _object == 'pull_request' else 'issues'}/9"}
        _data = {_object: _example, 'author': 'alice', 'assignees': ['bob', 'carol']}
        if _item.get('target_field') == 'data.reviewer':
            _data['reviewer'] = 'bob'
        elif _kind in ('gitea.pull_request.review_approved', 'gitea.pull_request.review_rejected',
                       'gitea.pull_request.review_comment'):
            _data['review'] = {'content': '请核对存档逻辑'}
        elif _item.get('target_field') == 'data.mentions':
            _data |= {'comment': {'body': '请 @bob 核对存档'}, 'mentions': ['bob']}
        _SAMPLES[_item['id']] = _SAMPLE | {
            'type': _kind, 'event_id': _kind + ':sample', 'repository': 'lab/game', 'data': _data,
        }


@admin.get('/samples')
def _samples():
    return _SAMPLES


class _Preview(BaseModel, extra='forbid'):
    draft: _Draft
    trace_id: str | None = None
    sample: str = 'gitea-push'


@admin.get('/history/{trace_id}')
def _history(request: Request, trace_id: str):
    store = request.app.state.store
    with store.transaction(write=False) as db:
        fields = store.read_config().get('sensitive_fields', [])
        event = events.load_envelope(db, trace_id, fields)
    if event is None:
        raise HTTPException(404, '历史事件不存在')
    return redact(event, fields)


def _preview_messages(request, form):
    event = _history(request, form.trace_id) if form.trace_id is not None else _SAMPLES.get(form.sample)
    if event is None:
        raise HTTPException(404, '示例事件不存在')
    draft = form.draft.model_dump()
    try:
        _validate_draft(form.draft)
        return {'event': event, 'messages': {kind: _render(event, draft, kind) for kind in _LABELS}}
    except TemplateError as exc:
        raise HTTPException(422, str(exc)) from None


@admin.post('/preview')
def _preview(request: Request, form: _Preview):
    return _preview_messages(request, form)


class _TemplateTest(_Preview):
    target_channel_id: str = Field(pattern=r'\S')


@admin.post('/test')
def _test(request: Request, form: _TemplateTest):
    preview = _preview_messages(request, form)
    return channels.send_test(request.app.state.store, request.app.state.channel_adapters,
                              target_channel_id=form.target_channel_id,
                              message=preview['messages']['webhook'].body, actor=request.state.actor,
                              action='templates.test', event=preview['event'])
