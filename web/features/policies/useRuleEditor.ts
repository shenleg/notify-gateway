// 管理通知规则页的加载和有序规则编辑流程。
import { useEffect, useRef, useState } from 'react';
import { loadRulePage, saveRules } from './ruleRequests';
import type { Draft, Instance, Route, RuleTemplate, Target } from './ruleTypes';

const emptyRoute: Route = {
  id: '', enabled: false, source_id: '', event_type: '', conditions: [], channel_ids: [], template_id: '', stop: false,
};
const emptyTargets: Record<Target['kind'], Target> = {
  fixed_person: { kind: 'fixed_person', person_id: '' },
  dynamic_person: { kind: 'dynamic_person', field: '', include_actor: false },
  group_chat: { kind: 'group_chat', alias: '' },
};

/** 加载路由规则及表单数据；返回数据和加载错误，失败不抛出请求异常。 */
export function useRuleEditor() {
  const [data, setData] = useState<Awaited<ReturnType<typeof loadRulePage>>>();
  const [error, setError] = useState('');

  useEffect(() => {
    loadRulePage().then(setData).catch(err => setError(err.message));
  }, []);

  return { data, error };
}

/**
 * 从 initial 建立有序草稿；templates 和 channels 用于计算每条规则可选项。
 * 返回编辑、保存动作与反馈；readRules 遇无效条件 JSON 会抛错，保存失败就地记录。
 */
export function useOrderedRules(initial: Route[], templates: RuleTemplate[], channels: Instance[]) {
  const sequence = useRef(initial.length);
  const [routes, setRoutes] = useState<Draft[]>(() => initial.map((route, key) => ({
    ...route, key, conditions: JSON.stringify(route.conditions, null, 2),
  })));
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');

  function edit(next: Draft[]) {
    setRoutes(next);
    setNotice('');
    setError('');
  }

  function change(key: number, values: Partial<Draft>) {
    edit(routes.map(route => route.key === key ? { ...route, ...values } : route));
  }

  function add() {
    const key = sequence.current++;
    edit([...routes, { ...emptyRoute, conditions: '', key }]);
    return key;
  }

  function addExample(example: RuleTemplate & { event_type: string }) {
    let id = example.id;
    for (let suffix = 2; routes.some(route => route.id === id); suffix++) id = `${example.id}-${suffix}`;
    const key = sequence.current++;
    edit([...routes, { ...emptyRoute, id, event_type: example.event_type, template_id: example.id,
      conditions: JSON.stringify(example.rule_example?.conditions ?? { field: 'repository', op: 'eq', value: '组织名/仓库名' }, null, 2),
      targets: example.target_field ? [{ kind: 'dynamic_person', field: example.target_field, include_actor: false }] : undefined,
      key }]);
    return key;
  }

  function remove(key: number) {
    edit(routes.filter(route => route.key !== key));
  }

  function move(from: number, to: number) {
    if (from === to || !routes[from] || !routes[to]) return;
    const next = [...routes];
    const [moved] = next.splice(from, 1);
    next.splice(to, 0, moved);
    edit(next);
  }

  function toggleChannel(route: Draft, id: string, checked: boolean) {
    change(route.key, { channel_ids: checked ? [...route.channel_ids, id] : route.channel_ids.filter(key => key !== id) });
  }

  function addTarget(route: Draft, kind: Target['kind']) {
    change(route.key, { targets: [...route.targets ?? [], emptyTargets[kind]] });
  }

  function updateTarget(route: Draft, index: number, target: Target) {
    change(route.key, { targets: route.targets?.map((item, i) => i === index ? target : item) });
  }

  function removeTarget(route: Draft, index: number) {
    const remaining = route.targets?.filter((_, i) => index !== i);
    change(route.key, { targets: remaining?.length ? remaining : undefined });
  }

  function choicesFor(route: Draft) {
    const channelType = templates.find(template => template.id === route.template_id)?.channel_type;
    const selected = channels.filter(channel => route.channel_ids.includes(channel.id));
    return {
      templates: templates.filter(template => !template.event_type || route.event_type === template.event_type),
      // 已选渠道即使不符合新模板也须留在界面上，方便管理员主动取消。
      channels: channels.filter(channel => !channelType || channel.type === channelType || route.channel_ids.includes(channel.id)),
      channelType,
      fixedChannels: selected.filter(channel => channel.type !== 'smtp' && channel.type !== 'nwt'),
      usesPeople: selected.some(channel => channel.type === 'smtp' || channel.type === 'nwt'),
      allowGroup: selected.some(channel => channel.type === 'nwt'),
    };
  }

  function readRules(): Route[] {
    return routes.map(({ key, conditions, ...route }, index) => {
      try { return { ...route, conditions: JSON.parse(conditions.trim() || '[]') }; }
      catch { throw new Error(`第 ${index + 1} 条规则：组合条件不是有效的 JSON`); }
    });
  }

  async function save() {
    setNotice('');
    setError('');
    setBusy(true);
    try {
      const incomplete = routes.findIndex(route => !route.id.trim() || !route.source_id || !route.event_type.trim() ||
        route.targets?.some(target => !(target.kind === 'fixed_person' ? target.person_id
          : target.kind === 'group_chat' ? target.alias : target.field.trim())));
      if (incomplete !== -1) throw new Error(`第 ${incomplete + 1} 条规则：请打开设置并填写必填字段`);
      await saveRules(readRules());
      setNotice('路由规则已保存');
    } catch (err) { setError((err as Error).message); }
    finally { setBusy(false); }
  }

  return { routes, busy, notice, error, add, addExample, remove, move, change, toggleChannel,
    addTarget, updateTarget, removeTarget, choicesFor, readRules, save };
}
