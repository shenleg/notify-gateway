// 管理按事件源组织的规则草稿、组内排序和整表保存。
import { useEffect, useRef, useState } from 'react';
import { loadRulePage, saveRules } from './ruleRequests';
import type { Draft, Instance, Route, RuleTemplate, Target } from './ruleTypes';

type RuleIssue = { message: string; route?: Draft };

class DraftError extends Error {
  constructor(message: string, readonly route: Draft) { super(message); }
}

function groupRoutes(routes: Draft[]) {
  const groups = new Map<string, Draft[]>();
  for (const route of routes) {
    const group = groups.get(route.source_id);
    if (group) group.push(route);
    else groups.set(route.source_id, [route]);
  }
  return groups;
}

const duplicateIdMessage = '规则标识重复，同一网关内必须唯一';

function findDuplicateIds(routes: Draft[]) {
  const seen = new Set<string>();
  const duplicates = new Set<string>();
  for (const { id } of routes) {
    if (!id) continue;
    if (seen.has(id)) duplicates.add(id);
    seen.add(id);
  }
  return duplicates;
}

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
 * 返回编辑、保存动作与反馈；readRules 遇重名或无效条件 JSON 会抛错，保存失败就地记录。
 */
export function useOrderedRules(initial: Route[], templates: RuleTemplate[], channels: Instance[]) {
  const sequence = useRef(initial.length);
  const [routes, setRoutes] = useState<Draft[]>(() => initial.map((route, key) => ({
    ...route, key, conditions: JSON.stringify(route.conditions, null, 2),
  })));
  const [saved, setSaved] = useState(routes);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const [issue, setIssue] = useState<RuleIssue>();
  const groups = groupRoutes(routes);
  const duplicateIds = findDuplicateIds(routes);
  const savedGroups = groupRoutes(saved);
  const dirtySources = [...new Set([...groups.keys(), ...savedGroups.keys()])].filter(source => {
    const current = groups.get(source) ?? [];
    const previous = savedGroups.get(source) ?? [];
    return current.length !== previous.length || current.some((route, index) => route !== previous[index]);
  });

  function edit(next: Draft[]) {
    setRoutes(next);
    setNotice('');
    setIssue(undefined);
  }

  function change(key: number, values: Partial<Draft>) {
    edit(routes.map(route => route.key === key ? { ...route, ...values } : route));
  }

  function add(sourceId: string) {
    const key = sequence.current++;
    edit([...routes, { ...emptyRoute, source_id: sourceId, conditions: '', key }]);
    return key;
  }

  function addExample(sourceId: string, example: RuleTemplate & { event_type: string }) {
    let id = example.id;
    for (let suffix = 2; routes.some(route => route.id === id); suffix++) id = `${example.id}-${suffix}`;
    const key = sequence.current++;
    edit([...routes, { ...emptyRoute, source_id: sourceId, id, event_type: example.event_type, template_id: example.id,
      conditions: JSON.stringify(example.rule_example?.conditions ?? { field: 'repository', op: 'eq', value: '组织名/仓库名' }, null, 2),
      targets: example.target_field ? [{ kind: 'dynamic_person', field: example.target_field, include_actor: false }] : undefined,
      key }]);
    return key;
  }

  function remove(key: number) {
    edit(routes.filter(route => route.key !== key));
  }

  function move(sourceId: string, from: number, to: number) {
    const ordered = [...(groups.get(sourceId) ?? [])];
    if (from === to || !ordered[from] || !ordered[to]) return;
    const [moved] = ordered.splice(from, 1);
    ordered.splice(to, 0, moved);
    // 按原来的槽位放回本组，其他来源的规则及其顺序保持不变。
    let index = 0;
    edit(routes.map(route => route.source_id === sourceId ? ordered[index++] : route));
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

  function ruleIdError(route: Draft) {
    return duplicateIds.has(route.id) ? duplicateIdMessage : undefined;
  }

  function readRules(drafts = routes): Route[] {
    const duplicates = drafts === routes ? duplicateIds : findDuplicateIds(drafts);
    if (duplicates.size) {
      const conflicts = drafts.filter(route => duplicates.has(route.id));
      // 优先定位造成冲突的新增或重命名规则，而不是已经生效的同名规则。
      const edited = conflicts.find(route => !saved.some(item => item.key === route.key && item.id === route.id));
      throw new DraftError(duplicateIdMessage, edited ?? conflicts[0]);
    }
    return drafts.map(({ key, name, conditions, ...route }, index) => {
      try { return { ...route, name: name?.trim() || undefined, conditions: JSON.parse(conditions.trim() || '[]') }; }
      catch { throw new DraftError('组合条件不是有效的 JSON', drafts[index]); }
    });
  }

  async function save() {
    setNotice('');
    setIssue(undefined);
    setBusy(true);
    try {
      const incomplete = routes.find(route => !route.id.trim() || !route.source_id || !route.event_type.trim() ||
        !route.channel_ids.length || route.targets?.some(target => !(target.kind === 'fixed_person' ? target.person_id
          : target.kind === 'group_chat' ? target.alias : target.field.trim())));
      if (incomplete) throw new DraftError('请填写必填字段并至少选择一个投递渠道', incomplete);
      await saveRules(readRules());
      setSaved(routes);
      setNotice('路由规则已保存');
    } catch (err) {
      const message = (err as Error).message;
      // 配置校验的索引指向提交的整表，而不是当前可见的来源分组。
      const index = /^(?:配置\.)?rules\.?\[(\d+)\]/.exec(message)?.[1];
      setIssue({ message, route: err instanceof DraftError ? err.route : index === undefined ? undefined : routes[Number(index)] });
    } finally { setBusy(false); }
  }

  return { routes, groups, dirtySources, busy, notice, issue, add, addExample, remove, move, change, toggleChannel,
    addTarget, updateTarget, removeTarget, choicesFor, ruleIdError, readRules, save };
}
