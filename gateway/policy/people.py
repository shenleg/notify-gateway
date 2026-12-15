"""管理人员目录，来源账号归属与联系方式共用 Store 的普通配置。"""

import sqlite3
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from gateway.runtime.config_schema import ConfigError

admin = APIRouter(prefix='/people')


class _Account(BaseModel, extra='forbid'):
    source_id: str
    account: str


class _Person(BaseModel, extra='forbid', str_strip_whitespace=True):
    # 与事件源名称同一展示上限，避免超长姓名挤占列表。
    name: str = Field(min_length=1, max_length=64)
    accounts: list[_Account]
    lan_account: str | None = Field(default=None, min_length=1)
    # 仅允许单个邮箱，不接受地址列表、显示名或额外邮件头；内网域名可以没有点号。
    email: str | None = Field(default=None, pattern=r'^[^@\s,;<>]+@[^@\s,;<>]+$')


class _PersonConfig(_Person):
    id: str = Field(pattern=r'^[a-zA-Z0-9_-]+$', max_length=128)


class _Directory(BaseModel):
    people: list[_PersonConfig]


def validate_config(value: list[dict]) -> None:
    """校验普通配置 value 中的人员及联系方式；成功无返回值，格式错误抛出 ValidationError。"""
    _Directory(people=value)


def _usable(account: str) -> bool:
    # 历史事件中的脱敏占位符不是账号，不能把不同操作人关联给同一个人。
    return bool(account) and account != '***' and account == account.strip()


class _Conflict(ConfigError):
    """标记人员归属冲突，供人员表单区分并发认领和普通输入错误。"""


def check_accounts(config: dict, db: sqlite3.Connection) -> None:
    """按 config 核对人员标识和账号归属，无需查询 db；引用无效或重复时抛出 ConfigError。"""
    sources = {source['id'] for source in config['sources']}
    ids, seen = set(), set()
    for index, person in enumerate(config.get('people', [])):
        if person['id'] in ids:
            raise _Conflict(f'people[{index}].id：人员标识重复')
        ids.add(person['id'])
        for offset, link in enumerate(person['accounts']):
            path = f'people[{index}].accounts[{offset}]'
            if link['source_id'] not in sources:
                raise ConfigError(f'{path}.source_id：请选择已配置的事件源实例')
            if not _usable(link['account']):
                raise ConfigError(f'{path}.account：请填写未脱敏的来源账号，不要带首尾空格')
            key = link['source_id'], link['account']
            if key in seen:
                raise _Conflict(f'{path}：同一事件源实例的账号只能关联一次')
            seen.add(key)


def resolve_person(config: dict, source_id: str, account: str) -> dict:
    """从本次处理的配置快照 config 按实例 source_id 与来源账号 account 精确核对归属。

    未映射或已脱敏返回 unmapped，归属冲突返回 ambiguous，两者均无收件地址。
    mapped 带人员标识和两种联系方式，缺项为 None。配置缺少必需字段时抛出 KeyError。
    """
    if not _usable(account):
        return {'status': 'unmapped'}
    result = {'status': 'unmapped'}
    for person in config.get('people', []):
        if any(link['source_id'] == source_id and link['account'] == account for link in person['accounts']):
            # 独立解析未经网关校验的配置快照时，不可按排列顺序选择收件人。
            if result['status'] == 'mapped':
                return {'status': 'ambiguous'}
            result = {'status': 'mapped', 'person_id': person['id'], 'name': person['name'],
                      'lan_account': person.get('lan_account'), 'email': person.get('email')}
    return result


@admin.post('/resolve')
def _resolve(request: Request, value: _Account):
    return resolve_person(request.app.state.store.read_config(), value.source_id, value.account)


@admin.get('')
def _list(request: Request):
    return request.app.state.store.read_config().get('people', [])


@admin.post('', status_code=201)
def _create(request: Request, value: _Person):
    return _save(request, value, None)


@admin.put('/{person_id}')
def _update(request: Request, person_id: str, value: _Person):
    return _save(request, value, person_id)


def _save(request: Request, value: _Person, person_id: str | None):
    store = request.app.state.store
    person = {'id': person_id or uuid4().hex, **value.model_dump()}
    with store.transaction() as db:
        config = store.read_config()
        people = config.setdefault('people', [])
        if person_id is None:
            people.append(person)
        else:
            for index, old in enumerate(people):
                if old['id'] == person_id:
                    people[index] = person
                    break
            else:
                raise HTTPException(404, '未找到此人')
        store.audit(db, request.state.actor, 'person.update' if person_id else 'person.create')
        try:
            store.write_config(config)
        except _Conflict as exc:
            raise HTTPException(409, str(exc)) from None
    return person
