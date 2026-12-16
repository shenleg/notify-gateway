"""接入路由规则管理请求，并将规则业务错误映射为既有 HTTP 响应。"""

from fastapi import APIRouter, HTTPException, Request

from . import rule_data, rule_workflow
from .rule_schema import PushRule, Rule, RuleTest, Simulation

admin = APIRouter(prefix='/rules')
_ERRORS = {
    'source_missing': (422, '事件 JSON 中的事件源不存在'),
    'history_missing': (404, '历史事件不存在'),
    'task_missing': (422, '没有可测试的消息，请重新模拟'),
}


def _check_event_input(form: Simulation) -> None:
    if (form.trace_id is None) == (form.event is None):
        raise HTTPException(422, '请选择一个历史事件或粘贴事件 JSON')


@admin.get('')
def _list(request: Request):
    return rule_data.list_rules(request.app.state.store)


@admin.put('')
def _replace(request: Request, items: list[Rule]):
    return rule_data.replace_rules(request.app.state.store, request.state.actor, items)


@admin.post('/simulate')
def _preview(request: Request, form: Simulation):
    _check_event_input(form)
    state = request.app.state
    try:
        return rule_workflow.simulate(state.store, form, actor=request.state.actor,
                                      source_adapters=state.source_adapters)
    except rule_workflow.RuleWorkflowError as exc:
        raise HTTPException(*_ERRORS[exc.reason]) from None


@admin.post('/test')
def _test(request: Request, form: RuleTest):
    _check_event_input(form)
    state = request.app.state
    try:
        return rule_workflow.send_test(state.store, form, actor=request.state.actor,
                                       source_adapters=state.source_adapters, channel_adapters=state.channel_adapters)
    except rule_workflow.RuleWorkflowError as exc:
        raise HTTPException(*_ERRORS[exc.reason]) from None


@admin.get('/push')
def _get(request: Request):
    return rule_data.read_push_rule(request.app.state.store)


@admin.put('/push')
def _save(request: Request, rule: PushRule):
    return rule_data.save_push_rule(request.app.state.store, request.state.actor, rule)
