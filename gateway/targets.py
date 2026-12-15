"""在统一事件和配置快照上解析个人、群聊目标，并维护群聊通讯录。"""

from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from .config_schema import ConfigError
from .people import resolve_person

admin = APIRouter(prefix='/group-chats')
_ALIAS = r'^[\w.-]+$'


class FixedPerson(BaseModel, extra='forbid'):
    """用人员目录标识 person_id 选择固定人员；非法输入抛出 ValidationError。"""

    kind: Literal['fixed_person']
    person_id: str = Field(pattern=r'^[a-zA-Z0-9_-]+$', max_length=128)


class DynamicPerson(BaseModel, extra='forbid'):
    """从事件 field 提取当前来源账号，可用 include_actor 覆盖默认排除；非法输入抛出 ValidationError。"""

    kind: Literal['dynamic_person']
    field: str = Field(pattern=r'^[\w-]+(?:\.[\w-]+)*$', max_length=256)
    include_actor: bool = Field(default=False, strict=True)


class GroupChat(BaseModel, extra='forbid'):
    """通过 alias 引用群聊通讯录；非法别名抛出 ValidationError。"""

    kind: Literal['group_chat']
    alias: str = Field(pattern=_ALIAS, max_length=128)


class _GroupEntry(BaseModel, extra='forbid'):
    alias: str = Field(pattern=_ALIAS, max_length=128)
    group_id: str = Field(min_length=1, max_length=4096)


def validate_group_chats(value: list[dict]) -> None:
    """校验群聊通讯录 value；无返回值，非法结构或重复别名抛出配置异常。"""
    if not isinstance(value, list):
        raise ConfigError('必须填写群聊通讯录列表')
    seen = set()
    for index, item in enumerate(value):
        entry = _GroupEntry.model_validate(item)
        if entry.alias in seen:
            raise ConfigError(f'[{index}].alias：群聊别名重复')
        if not entry.group_id.strip() or entry.group_id != entry.group_id.strip():
            raise ConfigError(f'[{index}].group_id：请填写不带首尾空白的原始群聊 ID')
        seen.add(entry.alias)


@admin.get('')
def _groups(request: Request):
    return request.app.state.store.read_config().get('group_chats', [])


@admin.put('')
def _replace_groups(request: Request, entries: list[_GroupEntry]):
    store = request.app.state.store
    with store.transaction() as db:
        config = store.read_config()
        config['group_chats'] = [entry.model_dump() for entry in entries]
        store.audit(db, request.state.actor, 'group_chats.update')
        store.write_config(config)
    return config['group_chats']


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


def resolve_targets(event: dict, config: dict, targets: list[FixedPerson | DynamicPerson | GroupChat]) -> list[dict]:
    """按 targets 顺序解析 event 的个人和群聊目标；不读取存储也不依赖渠道。

    返回逐目标结果，mapped 携带人员和联系方式或原始群聊 ID，其他状态携带具体 reason；
    动态字段接受单个账号或数组；未知/混合项单独跳过。无效配置缺字段时抛出 KeyError。
    """
    directory = {person['id']: person for person in config.get('people', [])}
    groups = {entry['alias']: entry['group_id'] for entry in config.get('group_chats', [])}
    actor = event.get('actor')
    actor_id = (resolve_person(config, event['source_id'], actor).get('person_id')
                if isinstance(actor, str) and any(isinstance(t, DynamicPerson) for t in targets) else None)
    results = []
    for target in targets:
        if isinstance(target, GroupChat):
            group_id = groups.get(target.alias)
            if group_id is None:
                results.append({'target': target.alias, 'status': 'unmapped', 'reason': '缺少群聊映射'})
            else:
                results.append({'target': target.alias, 'status': 'mapped', 'group_id': group_id})
            continue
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
