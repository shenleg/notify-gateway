"""删除事件源或投递渠道实例，不级联更改规则、人员和业务历史。"""

from typing import Literal

from gateway.runtime import instance_credentials
from gateway.runtime.store import Store


class RemovalBlocked(Exception):
    """携带管理员需要先解除的引用或处理的积压；消息按行列出原因。"""


def remove_instance(store: Store, kind: Literal['source', 'channel'], instance_id: str, actor: str) -> bool:
    """在一个写事务内核对引用和队列后移除实例及凭据，写入操作审计。

    不存在时返回 False；存在阻断项时抛出 RemovalBlocked，校验和存储异常透传。
    """
    section = {'source': 'sources', 'channel': 'channels'}[kind]
    with store.transaction() as db:
        config = store.read_config()
        instance = next((item for item in config[section] if item['id'] == instance_id), None)
        if instance is None:
            return False
        reasons = _references(config, kind, instance_id)
        if kind == 'source':
            pending = db.execute("SELECT count(*) FROM events WHERE source_id=? AND status='pending'",
                                 (instance_id,)).fetchone()[0]
            if pending:
                reasons.append(f'还有 {pending} 个待处理事件，请等待处理完成。')
        column = 'source_id' if kind == 'source' else 'channel_id'
        active = db.execute(f'''SELECT count(*) FROM deliveries WHERE {column}=? AND
            (status IN ('pending', 'sending', 'recovery_hold') OR next_retry_at IS NOT NULL)''',
                            (instance_id,)).fetchone()[0]
        if active:
            reasons.append(f'还有 {active} 个未完成的投递任务，请先处理积压、重试或待核对任务。')
        if reasons:
            raise RemovalBlocked('\n'.join(reasons))

        config[section].remove(instance)
        instance_credentials.revoke(db, kind, instance_id)
        store.audit(db, actor, f'{kind}.delete', details={'instance_id': instance_id})
        store.write_config(config)
    return True


def _references(config, kind, instance_id):
    rules = [rule['id'] for rule in config.get('rules', [])
             if (rule['source_id'] == instance_id if kind == 'source' else instance_id in rule['channel_ids'])]
    reasons = []
    if rules:
        reasons.append('路由规则仍在引用：' + '、'.join(rules) + '。请先解除绑定。')
    if kind == 'source':
        people = [person['name'] for person in config.get('people', [])
                  if any(link['source_id'] == instance_id for link in person['accounts'])]
        if people:
            reasons.append('人员目录仍有关联账号：' + '、'.join(people) + '。请先解除关联。')
    return reasons
