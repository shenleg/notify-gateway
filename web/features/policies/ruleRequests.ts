// 封装通知规则页的同源读取、保存、规则模拟与显式目标测试发送。
import { api } from '../../shared/api/api';
import type { History, Instance, Person, Plan, PushRule, Route, RuleTemplate, SimulationInput } from './ruleTypes';

const path = 'admin/rules';

/** 并行加载规则页及表单所需数据；返回具名结果，任一读取失败时拒绝。 */
export async function loadRulePage() {
  const [sources, channels, rule, routes, templates, people, history, groups] = await Promise.all([
    api<Instance[]>('admin/sources'), api<Instance[]>('admin/channels'), api<PushRule>(`${path}/push`),
    api<Route[]>(path), api<RuleTemplate[]>('admin/templates'), api<Person[]>('admin/people'),
    api<History[]>('admin/events'), api<{ alias: string }[]>('admin/group-chats'),
  ]);
  return { sources, channels, rule, routes, templates, people, history, groups };
}

/** 按 routes 的顺序整表保存规则并返回保存值；请求失败时拒绝。 */
export function saveRules(routes: Route[]) {
  return api<Route[]>(path, 'PUT', routes);
}

/** 保存主分支推送 rule 并返回保存值；请求失败时拒绝。 */
export function savePushRule(rule: PushRule) {
  return api<PushRule>(`${path}/push`, 'PUT', rule);
}

/** 用 input 的草稿和事件请求规则模拟，返回计划；请求失败时拒绝。 */
export function simulateRules(input: SimulationInput) {
  return api<Plan>(`${path}/simulate`, 'POST', input);
}

/** 重算 input 并将 taskIndex 对应内容发往显式 targetChannelId，返回发送结果；请求失败时拒绝。 */
export function sendRuleTest(input: SimulationInput, taskIndex: number, targetChannelId: string) {
  return api<{ status: string; detail: string }>(`${path}/test`, 'POST', {
    ...input, task_index: taskIndex, target_channel_id: targetChannelId,
  });
}
