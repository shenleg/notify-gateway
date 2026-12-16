"""按通知策略为统一事件求值，返回规则结果与去重后的拟投递任务。"""

from gateway.delivery import channels, smtp
from gateway.records.logs import redact
from . import conditions, templates
from .rule_schema import PushRule, Rule
from .targets import resolve_targets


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
