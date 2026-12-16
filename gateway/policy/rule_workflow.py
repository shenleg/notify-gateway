"""编排规则模拟、成功审计与显式目标测试发送，不创建正式投递任务。"""

from collections.abc import Mapping
from typing import Literal

from gateway.adapter_sdk import Adapter, SourceManifest
from gateway.delivery import channels, external_channels
from gateway.delivery.delivery_result import SendResult
from gateway.records.logs import redact
from gateway.runtime.store import Store
from . import rule_data, rules
from .rule_schema import RuleTest, Simulation


class RuleWorkflowError(ValueError):
    """携带调用方可区分的失败原因：事件源、历史事件或待测试任务不存在。"""

    def __init__(self, reason: Literal['source_missing', 'history_missing', 'task_missing']):
        super().__init__(reason)
        self.reason = reason


def _plan(store: Store, form: Simulation,
          source_adapters: Mapping[str, Adapter[SourceManifest]]) -> tuple[dict, dict, list[str]]:
    config, event = rule_data.load_simulation(store, form, source_adapters)
    if event is None:
        raise RuleWorkflowError('source_missing' if form.event is not None else 'history_missing')
    return rules.evaluate(event, config), event, config.get('sensitive_fields', [])


def simulate(store: Store, form: Simulation, *, actor: str,
             source_adapters: Mapping[str, Adapter[SourceManifest]]) -> dict:
    """用 form 的草稿与事件返回模拟计划，成功后为 actor 审计，不保存规则或入队。

    事件输入须已完成二选一校验；source_adapters 提供来源脱敏字段。
    事件不可用时抛出 RuleWorkflowError，配置校验或存储异常透传。
    """
    plan, _, _ = _plan(store, form, source_adapters)
    rule_data.audit_simulation(store, actor)
    return plan


def send_test(store: Store, form: RuleTest, *, actor: str,
              source_adapters: Mapping[str, Adapter[SourceManifest]],
              channel_adapters: external_channels.Registry) -> SendResult:
    """重算 form，向指定测试渠道发送所选正文，返回脱敏结果并为 actor 审计。

    事件输入须已完成二选一校验；source_adapters 提供脱敏字段，channel_adapters 提供发送适配器。
    事件或任务不可用时抛出 RuleWorkflowError；发送模块的目标校验及存储异常透传。
    """
    plan, event, sensitive_fields = _plan(store, form, source_adapters)
    tasks = plan['tasks']
    if form.task_index >= len(tasks):
        raise RuleWorkflowError('task_missing')
    # 读取事件时为匹配保留了真实 source_id；测试发送前仍要应用当前脱敏配置。
    # 正式计划的地址不能成为测试目标，只复用所选正文和脱敏业务事件。
    return channels.send_test(store, channel_adapters, target_channel_id=form.target_channel_id,
                              message=tasks[form.task_index]['message'], actor=actor,
                              action='rules.test', event=redact(event, sensitive_fields))
