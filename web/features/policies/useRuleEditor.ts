// 管理通知规则页的加载、主分支推送草稿和有序规则编辑流程。
import { useEffect, useRef, useState } from 'react';
import { loadRulePage, savePushRule, saveRules } from './ruleRequests';
import type { Draft, Instance, PushRule, Route, RuleTemplate, Target } from './ruleTypes';

const emptyRoute: Route = {
  id: '', enabled: false, source_id: '', event_type: '', conditions: [], channel_ids: [], template_id: '', stop: false,
};
const emptyTargets: Record<Target['kind'], Target> = {
  fixed_person: { kind: 'fixed_person', person_id: '' },
  dynamic_person: { kind: 'dynamic_person', field: '', include_actor: false },
  group_chat: { kind: 'group_chat', alias: '' },
};

/** 加载规则页数据并管理主分支推送草稿；返回页面数据、保存动作与反馈，读取或保存错误就地记录。 */
export function useRuleEditor() {
  const [data, setData] = useState<Awaited<ReturnType<typeof loadRulePage>>>();
  const [rule, setRule] = useState<PushRule>();
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    loadRulePage().then(loaded => {
      setData(loaded);
      setRule(loaded.rule);
    }).catch(err => setError(err.message));
  }, []);

  function changePushRule(values: Partial<PushRule>) {
    if (!rule) return;
    setRule({ ...rule, ...values });
    setSaved(false);
    setError('');
  }

  async function savePush() {
    if (!rule) return;
    setBusy(true);
    setError('');
    try {
      setRule(await savePushRule(rule));
      setSaved(true);
    } catch (err) { setError((err as Error).message); }
    finally { setBusy(false); }
  }

  const pushChoices = {
    sources: data?.sources.filter(source => source.type === 'gitea') ?? [],
    channels: data?.channels.filter(channel => channel.type === 'webhook') ?? [],
    templates: data?.templates.filter(template => !template.event_type) ?? [],
  };
  return { data, pushChoices, rule, busy, saved, error, changePushRule, savePush };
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
    edit([...routes, { ...emptyRoute, conditions: '', key: sequence.current++ }]);
  }

  function addExample(example: RuleTemplate & { event_type: string }) {
    let id = example.id;
    for (let suffix = 2; routes.some(route => route.id === id); suffix++) id = `${example.id}-${suffix}`;
    edit([...routes, { ...emptyRoute, id, event_type: example.event_type, template_id: example.id,
      conditions: JSON.stringify({ field: 'repository', op: 'eq', value: '组织名/仓库名' }, null, 2),
      targets: example.target_field ? [{ kind: 'dynamic_person', field: example.target_field, include_actor: false }] : undefined,
      key: sequence.current++ }]);
  }

  function remove(key: number) {
    edit(routes.filter(route => route.key !== key));
  }

  function move(index: number, offset: number) {
    const next = [...routes];
    [next[index], next[index + offset]] = [next[index + offset], next[index]];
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
    return {
      templates: templates.filter(template => !(template.event_type || template.id === 'gitea-push') ||
        route.event_type === (template.event_type || 'gitea.push')),
      // 已选渠道即使不符合新模板也须留在界面上，方便管理员主动取消。
      channels: channels.filter(channel => !channelType || channel.type === channelType || route.channel_ids.includes(channel.id)),
      channelType,
      showTargets: !!route.targets?.length || channels.some(channel =>
        ['smtp', 'nwt'].includes(channel.type) && route.channel_ids.includes(channel.id)),
      allowGroup: channels.some(channel => channel.type === 'nwt' && route.channel_ids.includes(channel.id)),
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
      await saveRules(readRules());
      setNotice('路由规则已保存');
    } catch (err) { setError((err as Error).message); }
    finally { setBusy(false); }
  }

  return { routes, busy, notice, error, add, addExample, remove, move, change, toggleChannel,
    addTarget, updateTarget, removeTarget, choicesFor, readRules, save };
}
