"""管理有序路由规则和默认关闭的首登示例，为实际处理和模拟提供相同的求值结果。"""

import sqlite3

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, JsonValue

from gateway.delivery import channels, smtp
from gateway.processing import events
from gateway.records.logs import redact
from gateway.runtime.config_schema import ConfigError
from . import conditions, templates
from .targets import DynamicPerson, FixedPerson, GroupChat, resolve_targets

admin = APIRouter(prefix='/rules')


class PushRule(BaseModel, extra='forbid', str_strip_whitespace=True):
    """按来源、仓库全名和分支绑定出站实例；返回规范化表单，字段错误抛出 ValidationError。"""

    enabled: bool = Field(default=False, strict=True)
    source_id: str = ''
    repository: str = ''
    branch: str = 'main'
    channel_id: str = ''
    template_id: str | None = None


def validate_rule(rule: PushRule, config: dict) -> None:
    """核对 rule 对 config 的引用；通过时无返回值，缺少必要绑定时抛出 ValueError。"""
    templates.resolve(config, rule.template_id)
    if not rule.enabled:
        return
    if not any(s['id'] == rule.source_id and s['type'] == 'gitea' for s in config['sources']):
        raise ValueError('请选择 Gitea 事件源')
    if not rule.repository or not rule.branch:
        raise ValueError('请填写仓库全名和分支')
    if not any(c['id'] == rule.channel_id and c['type'] == 'webhook' for c in config['channels']):
        raise ValueError('请选择出站 Webhook 实例')


class Rule(BaseModel, extra='forbid'):
    """由来源、事件类型、筛选条件和投递选项构造一条规则；非法字段抛出 ValidationError。"""

    id: str = Field(pattern=r'^[\w.-]+$', max_length=128)
    enabled: bool = Field(default=False, strict=True)
    source_id: str = Field(pattern=r'\S')
    event_type: str = Field(pattern=r'\S')
    conditions: dict | list[dict] = Field(default_factory=list)
    channel_ids: list[str] = Field(min_length=1)
    template_id: str = ''
    stop: bool = Field(default=False, strict=True)
    targets: list[FixedPerson | DynamicPerson | GroupChat] | None = Field(default=None, min_length=1)


def validate_config(items: list) -> None:
    """检查有序列表 items 的规则结构和标识；无返回值，错误抛出 ConfigError 或 ValidationError。"""
    if not isinstance(items, list):
        raise ConfigError('必须填写规则列表')
    seen = {'push_rule'}  # 首登示例参与同一条处理记录，保留独立标识。
    for i, item in enumerate(items):
        rule = Rule.model_validate(item)
        if rule.id in seen:
            raise ConfigError(f'[{i}].id：规则标识重复或已保留')
        seen.add(rule.id)
        try:
            conditions.validate(rule.conditions)
        except ConfigError as exc:
            raise ConfigError(f'[{i}].conditions：{exc}') from None


@admin.get('')
def _list(request: Request):
    return [Rule.model_validate(item).model_dump(exclude_none=True)
            for item in request.app.state.store.read_config().get('rules', [])]


@admin.put('')
def _replace(request: Request, items: list[Rule]):
    store = request.app.state.store
    with store.transaction() as db:
        config = store.read_config()
        config['rules'] = [rule.model_dump(exclude_none=True) for rule in items]
        store.audit(db, request.state.actor, 'rules.update')
        store.write_config(config)
    return config['rules']


def check_bindings(config: dict, db: sqlite3.Connection) -> None:
    """核对 config 内规则与实例的绑定，不读取事务 db；失败抛出带分区的 ConfigError。"""
    sources = {s['id'] for s in config['sources']}
    channels = {c['id']: c['type'] for c in config['channels']}
    for i, item in enumerate(config.get('rules', [])):
        if item['source_id'] not in sources:
            raise ConfigError(f'rules[{i}].source_id：事件源不存在')
        if not channels.keys() >= set(item['channel_ids']):
            raise ConfigError(f'rules[{i}].channel_ids：渠道不存在')
        template_id = item.get('template_id')
        path = f'rules[{i}].template_id'
        try:
            template = templates.resolve(config, template_id)
        except templates.TemplateError as exc:
            raise ConfigError(f'{path}：{exc}') from None
        required_type = 'gitea.push' if template_id == 'gitea-push' else template.get('event_type')
        if required_type and item['event_type'] != required_type:
            raise ConfigError(f'{path}：模板不适用于此事件类型')
        # 个人示例不能退化成向固定端点广播，也不能改用与模板语义无关的目标。
        if channel_type := template.get('channel_type'):
            if any(channels[key] != channel_type for key in item['channel_ids']):
                raise ConfigError(f'rules[{i}].channel_ids：此示例只支持邮件渠道')
        if field := template.get('target_field'):
            targets = item.get('targets') or []
            if not targets or any(t['kind'] != 'dynamic_person' or t['field'] != field for t in targets):
                raise ConfigError(f'rules[{i}].targets：此示例的动态账号字段必须为 {field}')
    if 'push_rule' in config:
        rule = PushRule.model_validate(config['push_rule'])
        try:
            validate_rule(rule, config)
        except ValueError as exc:
            raise ConfigError(f'push_rule：{exc}') from None


def _ordered(config):
    # 保留首登表单和旧 YAML 的位置与语义，但任务必须参与全事件去重。
    push = PushRule(**config.get('push_rule', {}))
    if push.enabled:
        yield Rule(id='push_rule', enabled=True, source_id=push.source_id, event_type='gitea.push',
                   channel_ids=[push.channel_id], template_id=push.template_id or ''), push
    for item in config.get('rules', []):
        yield Rule.model_validate(item), None


def _match(event, rule, push):
    if event['source_id'] != rule.source_id:
        return 'unmatched', '事件源不匹配'
    if event['type'] != rule.event_type:
        return 'unmatched', '事件类型不匹配'
    if push:
        if event.get('repository') != push.repository:
            return 'unmatched', '仓库不匹配'
        if event.get('branch') != push.branch:
            return 'unmatched', '分支不匹配'
    if not conditions.matches(event, rule.conditions):
        return 'filtered', '条件不满足，已过滤'
    return 'matched', '命中主分支推送' if push else '已匹配'


def evaluate(event: dict, config: dict, *, is_closed=None) -> dict:
    """按配置 config 试算统一 event，返回状态、逐条原因和去重任务；is_closed 可判断规则或渠道是否关闭，不写入或发送；非法规则抛出 ValidationError。"""
    instances = {item['id']: item for item in config['channels']}
    results, tasks = [], []
    seen = set()
    fields = config.get('sensitive_fields', [])
    template_event = redact(event, fields)
    status = 'unmatched'
    for rule, push in _ordered(config):
        if not rule.enabled:
            continue
        outcome, reason = _match(event, rule, push)
        if outcome == 'filtered' and status == 'unmatched':
            status = 'filtered'
        render_failed = False
        if outcome == 'matched':
            status = 'matched'
            blocked = 0
            rule_closed = is_closed is not None and is_closed(None, rule.id)
            people = resolve_targets(event, config, rule.targets or [])
            for result in people:
                if result['status'] != 'mapped':
                    reason += f"，{result['target']}：{result['reason']}"
            for channel_id in rule.channel_ids:
                if rule_closed or (is_closed is not None and is_closed(channel_id, rule.id)):
                    blocked += 1
                    reason += f'，{channel_id} 已关闭通知'
                    continue
                channel = instances.get(channel_id)
                if not channel or not channel['enabled']:
                    reason += f'，{channel_id} 渠道不存在或未启用'
                    continue
                kind = channel['type']
                recipients = [(channel.get('url') if kind == 'smtp' else channels.resolve_address(channel), None, None, None)]
                # 旧试算支持 SMTP 的 url 形状，正式 SMTP 不允许此字段。
                if kind == 'nwt' or (kind == 'smtp' and (rule.targets or 'url' not in channel)):
                    recipients = []
                    if not rule.targets:
                        reason += f'，{channel_id} 未配置通知目标'
                    for target in people:
                        if target['status'] != 'mapped':
                            continue
                        if 'group_id' in target:
                            if kind == 'nwt':
                                recipients.append((channel['url'], None, 'group', target['group_id']))
                            continue
                        if kind == 'nwt':
                            account = target['lan_account']
                            if not account:
                                reason += f"，{channel_id}：{target['name']} 缺少内网通账号"
                                continue
                            recipients.append((channel['url'], target, 'user', account))
                        else:
                            address = target['email']
                            if not address or not smtp.valid_address(address):
                                detail = '缺少邮箱' if not address else '邮箱无效'
                                reason += f"，{channel_id}：{target['name']} {detail}"
                                continue
                            recipients.append((address, target, None, None))
                for address, person, target_kind, target_id in recipients:
                    if not address:
                        continue
                    scope = template_event
                    if person:
                        # 模板只需要展示名和稳定人员标识，不向模板暴露联系方式。
                        scope = template_event | {'recipient': redact({
                            'name': person['name'], 'person_id': person['person_id'],
                        }, fields)}
                    try:
                        message = templates.render_message(scope, config, rule.template_id, channel['type'])
                    except templates.TemplateError as exc:
                        render_failed = True
                        label = person['name'] if person else channel_id
                        reason += f'，{label} 模板渲染失败：{exc}'
                        continue
                    # 比较渠道实际发出的内容，而非模板标识。
                    key = (channel_id, address, target_kind, target_id, message)
                    if key in seen:
                        reason += f'，{channel_id} 重复通知已合并'
                        continue
                    seen.add(key)
                    tasks.append({'rule_id': rule.id, 'channel_id': channel_id, 'channel_type': channel['type'],
                                  'address': address,
                                  'message': message.body, 'subject': message.subject,
                                  **({'person_id': person['person_id']} if person else {}),
                                  **({'target_kind': target_kind, 'target_id': target_id} if target_kind else {})})
            if rule.stop and not rule_closed:
                outcome, reason = 'stopped', reason + '，停止后续匹配'
            elif blocked == len(rule.channel_ids):
                outcome = 'closed'
        results.append({'rule_id': rule.id, 'status': outcome, 'reason': reason, **({'render_failed': True} if render_failed else {})})
        if outcome == 'stopped':
            break
    summary = '；'.join(f"{r['rule_id']}：{r['reason']}" for r in results)
    return {'status': status, 'reason': summary or '未匹配任何路由规则', 'results': results, 'tasks': tasks}


class _PastedEvent(BaseModel, extra='forbid'):
    source_id: str = Field(pattern=r'\S')
    type: str = Field(pattern=r'\S')
    event_id: str = Field(pattern=r'\S')
    occurred_at: str | None = None
    actor: str | None = None
    repository: str | None = None
    branch: str | None = None
    data: dict[str, JsonValue] = Field(default_factory=dict)


class _Simulation(BaseModel, extra='forbid'):
    rules: list[Rule]
    push_rule: PushRule | None = None
    trace_id: str | None = None
    event: _PastedEvent | None = None


def _simulate(request: Request, form: _Simulation) -> tuple[dict, dict]:
    if (form.trace_id is None) == (form.event is None):
        raise HTTPException(422, '请选择一个历史事件或粘贴事件 JSON')
    store = request.app.state.store
    with store.transaction(write=False) as db:
        config = store.read_config()
        config['rules'] = [rule.model_dump() for rule in form.rules]
        if form.push_rule is not None:
            config['push_rule'] = form.push_rule.model_dump()
        validate_config(config['rules'])
        check_bindings(config, db)
        if form.event is not None:
            source_id = form.event.source_id
            source = next((item for item in config['sources'] if item['id'] == source_id), None)
            if source is None:
                raise HTTPException(422, '事件 JSON 中的事件源不存在')
            adapter = request.app.state.source_adapters.get(source['type'])
            fields = [*config.get('sensitive_fields', []), *(adapter.manifest.sensitive_fields if adapter else ())]
            envelope = redact(form.event.model_dump(exclude={'source_id'}, exclude_unset=True), fields)
            event = envelope | {'source_id': source_id}
        else:
            event = events.load_envelope(db, form.trace_id, config.get('sensitive_fields', []))
            if event is None:
                raise HTTPException(404, '历史事件不存在')
    return evaluate(event, config), redact(event, config.get('sensitive_fields', []))


@admin.post('/simulate')
def _preview(request: Request, form: _Simulation):
    plan, _ = _simulate(request, form)
    store = request.app.state.store
    with store.transaction() as db:
        store.audit(db, request.state.actor, 'rules.simulate')
    return plan


class _RuleTest(_Simulation):
    target_channel_id: str = Field(pattern=r'\S')
    task_index: int = Field(ge=0, strict=True)


@admin.post('/test')
def _test(request: Request, form: _RuleTest):
    plan, event = _simulate(request, form)
    tasks = plan['tasks']
    if form.task_index >= len(tasks):
        raise HTTPException(422, '没有可测试的消息，请重新模拟')
    # 只复用正文和脱敏业务事件；正式实例及地址都不能流入测试发送。
    return channels.send_test(request.app.state.store, request.app.state.channel_adapters,
                              target_channel_id=form.target_channel_id,
                              message=tasks[form.task_index]['message'], actor=request.state.actor,
                              action='rules.test', event=event)


@admin.get('/push')
def _get(request: Request):
    config = request.app.state.store.read_config()
    return PushRule(**config.get('push_rule', {})).model_dump(exclude_none=True)


@admin.put('/push')
def _save(request: Request, rule: PushRule):
    store = request.app.state.store
    with store.transaction() as db:
        config = store.read_config()
        previous = config.get('push_rule', {}).get('enabled', False)
        action = 'rule.enable' if rule.enabled else 'rule.disable'
        store.audit(db, request.state.actor, action if previous != rule.enabled else 'rule.update')
        config['push_rule'] = rule.model_dump(exclude_none=True)
        store.write_config(config)
    return config['push_rule']
