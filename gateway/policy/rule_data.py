"""通过现有配置、事件和审计存储读取规则输入、保存规则与记录模拟。"""

from collections.abc import Mapping

from gateway.adapter_sdk import Adapter, SourceManifest
from gateway.processing import events
from gateway.records.logs import redact
from gateway.runtime.store import Store
from .rule_schema import PushRule, Rule, Simulation, check_bindings, validate_config


def list_rules(store: Store) -> list[dict]:
    """从 store 返回有序规则；配置读取或模型校验失败时透传异常。"""
    return [Rule.model_validate(item).model_dump(exclude_none=True)
            for item in store.read_config().get('rules', [])]


def replace_rules(store: Store, actor: str, items: list[Rule]) -> list[dict]:
    """按 items 顺序整表替换规则并为 actor 审计；返回保存值，校验或写入失败时透传异常。"""
    with store.transaction() as db:
        config = store.read_config()
        config['rules'] = [rule.model_dump(exclude_none=True) for rule in items]
        store.audit(db, actor, 'rules.update')
        store.write_config(config)
    return config['rules']


def read_push_rule(store: Store) -> dict:
    """读取 store 的主分支推送规则，未配置则返回默认值；读取或校验失败时透传异常。"""
    config = store.read_config()
    return PushRule(**config.get('push_rule', {})).model_dump(exclude_none=True)


def save_push_rule(store: Store, actor: str, rule: PushRule) -> dict:
    """保存主分支推送 rule 并按启停变化为 actor 审计；返回保存值，失败时透传异常。"""
    with store.transaction() as db:
        config = store.read_config()
        previous = config.get('push_rule', {}).get('enabled', False)
        action = 'rule.enable' if rule.enabled else 'rule.disable'
        store.audit(db, actor, action if previous != rule.enabled else 'rule.update')
        config['push_rule'] = rule.model_dump(exclude_none=True)
        store.write_config(config)
    return config['push_rule']


def load_simulation(store: Store, form: Simulation,
                    source_adapters: Mapping[str, Adapter[SourceManifest]]) -> tuple[dict, dict | None]:
    """返回叠加 form 草稿的配置与脱敏事件；调用方须先校验事件输入二选一。

    source_adapters 提供粘贴事件所属来源的额外敏感字段；来源或历史记录不存在时事件为空，
    配置校验或读取失败时透传异常。不写配置、不入队。
    """
    with store.transaction(write=False) as db:
        config = store.read_config()
        config['rules'] = [rule.model_dump() for rule in form.rules]
        if form.push_rule is not None:
            config['push_rule'] = form.push_rule.model_dump()
        validate_config(config['rules'])
        check_bindings(config, db)
        fields = config.get('sensitive_fields', [])
        if form.event is None:
            return config, events.load_envelope(db, form.trace_id, fields)
        source_id = form.event.source_id
        source = next((item for item in config['sources'] if item['id'] == source_id), None)
        if source is None:
            return config, None
        adapter = source_adapters.get(source['type'])
        fields = [*fields, *(adapter.manifest.sensitive_fields if adapter else ())]
        envelope = redact(form.event.model_dump(exclude={'source_id'}, exclude_unset=True), fields)
        return config, envelope | {'source_id': source_id}


def audit_simulation(store: Store, actor: str) -> None:
    """为 actor 记录成功的规则模拟；不返回结果，审计写入失败时透传异常。"""
    with store.transaction() as db:
        store.audit(db, actor, 'rules.simulate')
