"""在统一事件和配置快照上解析个人目标，供正式处理、规则模拟及渠道复用。"""

from typing import Literal

from pydantic import BaseModel, Field

from .people import resolve_person


class FixedPerson(BaseModel, extra='forbid'):
    """用人员目录标识 person_id 选择固定人员；非法输入抛出 ValidationError。"""

    kind: Literal['fixed_person']
    person_id: str = Field(pattern=r'^[a-zA-Z0-9_-]+$', max_length=128)


class DynamicPerson(BaseModel, extra='forbid'):
    """从事件 field 提取当前来源账号，可用 include_actor 覆盖默认排除；非法输入抛出 ValidationError。"""

    kind: Literal['dynamic_person']
    field: str = Field(pattern=r'^[\w-]+(?:\.[\w-]+)*$', max_length=256)
    include_actor: bool = Field(default=False, strict=True)


def _field(event, path):
    value = event
    for piece in path.split('.'):
        if isinstance(value, dict):
            value = value.get(piece)
        elif isinstance(value, list) and piece.isascii() and piece.isdecimal() and int(piece) < len(value):
            value = value[int(piece)]
        else:
            return None
    return value


def resolve_targets(event: dict, config: dict, targets: list[FixedPerson | DynamicPerson]) -> list[dict]:
    """按 targets 顺序解析 event 的个人目标；不读取存储也不依赖渠道。

    返回逐目标结果，mapped 携带人员和联系方式，其他状态携带具体 reason；
    动态字段接受单个账号或数组；未知/混合项单独跳过。无效配置缺字段时抛出 KeyError。
    """
    directory = {person['id']: person for person in config.get('people', [])}
    actor = event.get('actor')
    actor_id = (resolve_person(config, event['source_id'], actor).get('person_id')
                if isinstance(actor, str) and any(isinstance(t, DynamicPerson) for t in targets) else None)
    results = []
    for target in targets:
        if isinstance(target, FixedPerson):
            person = directory.get(target.person_id)
            if person is None:
                results.append({'target': target.person_id, 'status': 'unmapped', 'reason': '人员目录中无此人员'})
            else:
                results.append({'target': target.person_id, 'status': 'mapped', 'person_id': person['id'],
                                'name': person['name'], 'email': person.get('email'),
                                'lan_account': person.get('lan_account')})
            continue
        accounts = _field(event, target.field)
        accounts = accounts if isinstance(accounts, list) else [accounts]
        if not accounts:
            results.append({'target': target.field, 'status': 'missing', 'reason': '动态字段没有来源账号'})
        seen = set()
        for account in accounts:
            if not isinstance(account, str) or not account or account == '***' or account != account.strip():
                results.append({'target': target.field, 'status': 'missing', 'reason': '动态字段缺少可用来源账号'})
                continue
            if account in seen:
                continue
            seen.add(account)
            person = resolve_person(config, event['source_id'], account)
            if not target.include_actor and (account == actor or (actor_id and actor_id == person.get('person_id'))):
                results.append({'target': account, 'status': 'excluded', 'reason': '已排除操作人'})
                continue
            reason = {'unmapped': '来源账号未映射', 'ambiguous': '来源账号映射冲突'}.get(person['status'])
            results.append({'target': account, **person, **({'reason': reason} if reason else {})})
    return results
