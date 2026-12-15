// 管理首登推送示例与有序路由规则；凭据仍由事件源和投递渠道页面维护。
import { useEffect, useRef, useState } from 'react';
import { api } from '../../shared/api/api';
import { GiteaExamples, type RuleTemplate as Template } from './GiteaExamples';
import { RuleSimulation } from './RuleSimulation';
import { Button, Empty, Loading } from '../../shared/ui/controls';

type Instance = { id: string; name: string; type: string; enabled: boolean; url?: string };
type PushRule = { template_id?: string; enabled: boolean; source_id: string; repository: string; branch: string; channel_id: string };
type Person = { id: string; name: string };
type Target = { kind: 'fixed_person'; person_id: string }
  | { kind: 'group_chat'; alias: string }
  | { kind: 'dynamic_person'; field: string; include_actor?: boolean };
type Route = {
  id: string; enabled: boolean; source_id: string; event_type: string;
  conditions: unknown; channel_ids: string[]; template_id: string; stop: boolean; targets?: Target[];
};
type Draft = Omit<Route, 'conditions'> & { key: number; conditions: string };
const routePath = 'admin/rules';
const emptyRoute: Route = {
  id: '', enabled: false, source_id: '', event_type: '', conditions: [], channel_ids: [], template_id: '', stop: false,
};

type History = { trace_id: string; type: string; repository?: string; received_at: string };

function OrderedRules({ sources, channels, templates, people, groups, initial, pushRule, history }: {
  sources: Instance[]; channels: Instance[]; templates: Template[]; people: Person[]; groups: { alias: string }[];
  initial: Route[]; pushRule: PushRule; history: History[];
}) {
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
  function move(index: number, offset: number) {
    const next = [...routes];
    [next[index], next[index + offset]] = [next[index + offset], next[index]];
    edit(next);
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
      await api(routePath, 'PUT', readRules());
      setNotice('路由规则已保存');
    } catch (err) { setError((err as Error).message); }
    finally { setBusy(false); }
  }

  return <><section className="rules">
    <h2>路由规则</h2>
    <p>按列表顺序匹配。已启用的主分支推送示例先执行。</p>
    <details className="route-help">
      <summary>组合条件写法</summary>
      <p>留空表示不过滤。用 <code>all</code>、<code>any</code>、<code>not</code> 组合条件，可用点号读取嵌套字段。</p>
      <p>比较：<code>eq</code>、<code>ne</code>、<code>gt</code>、<code>gte</code>、<code>lt</code>、<code>lte</code>；集合：<code>in</code>、<code>contains</code>；正则：<code>regex</code>。</p>
      <pre>{'{"not": {"field": "actor", "op": "regex", "value": "-bot$"}}'}</pre>
    </details>
    <form onSubmit={event => { event.preventDefault(); void save(); }}>
      <GiteaExamples templates={templates} add={example => {
        let id = example.id;
        for (let suffix = 2; routes.some(route => route.id === id); suffix++) id = `${example.id}-${suffix}`;
        edit([...routes, { ...emptyRoute, id, event_type: example.event_type, template_id: example.id,
          conditions: JSON.stringify({ field: 'repository', op: 'eq', value: '组织名/仓库名' }, null, 2),
          targets: example.target_field ? [{ kind: 'dynamic_person', field: example.target_field, include_actor: false }] : undefined,
          key: sequence.current++ }]);
      }} />
      {!routes.length && <Empty>暂无路由规则，可添加规则或从示例开始。</Empty>}
      {routes.map((route, index) => {
        const change = (values: Partial<Draft>) => edit(routes.map(item => item.key === route.key ? { ...item, ...values } : item));
        const channelType = templates.find(t => t.id === route.template_id)?.channel_type;
        const choices = channels.filter(c => !channelType || c.type === channelType || route.channel_ids.includes(c.id));
        return <fieldset className="route-card" key={route.key} disabled={busy}>
          <legend>第 {index + 1} 条规则</legend>
          <div className="route-fields">
            <label>规则标识<input required value={route.id} maxLength={128} onChange={e => change({ id: e.target.value })} /></label>
            <label>规则来源<select required value={route.source_id} onChange={e => change({ source_id: e.target.value })}>
              <option value="">请选择事件源</option>
              {sources.map(s => <option key={s.id} value={s.id}>{s.name}{!s.enabled && '（已停用）'}</option>)}
            </select></label>
            <label>事件类型<input required value={route.event_type} placeholder="gitea.push" onChange={e => change({ event_type: e.target.value })} /></label>
            <label>消息模板<select value={route.template_id} onChange={e => change({ template_id: e.target.value })}>
              <option value="">按事件类型选用默认模板</option>
              {templates.filter(t => !(t.event_type || t.id === 'gitea-push') ||
                route.event_type === (t.event_type || 'gitea.push'))
                .map(t => <option key={t.id} value={t.id}>{t.name}</option>)}
            </select></label>
          </div>
          <label>组合条件（JSON）<textarea rows={4} spellCheck={false} value={route.conditions}
            onChange={e => change({ conditions: e.target.value })} /></label>
          <fieldset className="route-channels">
            <legend>投递渠道实例</legend>
            {choices.map(c => <label className="rule-enable" key={c.id}>
              <input type="checkbox" checked={route.channel_ids.includes(c.id)} onChange={e => change({
                channel_ids: e.target.checked ? [...route.channel_ids, c.id] : route.channel_ids.filter(id => id !== c.id),
              })} />{c.name}{!c.enabled && '（已停用）'}
            </label>)}
            {!choices.length && <p>{channelType === 'smtp' ? '请先配置邮件渠道。' : '请先配置投递渠道。'}</p>}
          </fieldset>
          {((route.targets?.length ?? 0) > 0 || channels.some(c => ['smtp', 'nwt'].includes(c.type) && route.channel_ids.includes(c.id))) &&
            <fieldset className="route-channels">
              <legend>通知目标</legend>
              {(route.targets ?? []).map((target, i) => {
                const update = (value: Target) => change({ targets: route.targets?.map((item, j) => i === j ? value : item) });
                return <div key={i} className="route-fields">
                  {target.kind === 'fixed_person' ? <label>固定人员<select required value={target.person_id}
                    onChange={e => update({ ...target, person_id: e.target.value })}>
                    <option value="">请选择人员</option>
                    {people.map(person => <option key={person.id} value={person.id}>{person.name}</option>)}
                    {target.person_id && !people.some(person => person.id === target.person_id) &&
                      <option value={target.person_id}>已缺失的人员</option>}
                  </select></label> : target.kind === 'group_chat' ? <label>群聊别名<select required value={target.alias}
                    onChange={e => update({ ...target, alias: e.target.value })}>
                    <option value="">请选择群聊</option>
                    {groups.map(group => <option key={group.alias} value={group.alias}>{group.alias}</option>)}
                    {target.alias && !groups.some(group => group.alias === target.alias) &&
                      <option value={target.alias}>{target.alias}（缺少映射）</option>}
                  </select></label> : <>
                    <label>动态账号字段<input required value={target.field} placeholder="data.reviewers"
                      onChange={e => update({ ...target, field: e.target.value })} /></label>
                    <label className="rule-enable"><input type="checkbox" checked={target.include_actor ?? false}
                      onChange={e => update({ ...target, include_actor: e.target.checked })} />包含操作人</label>
                  </>}
                  <button type="button" className="plain" onClick={() => {
                    const remaining = route.targets?.filter((_, j) => j !== i);
                    change({ targets: remaining?.length ? remaining : undefined });
                  }}>移除目标</button>
                </div>;
              })}
              <div className="route-controls">
                <button type="button" className="plain" onClick={() => change({
                  targets: [...route.targets ?? [], { kind: 'fixed_person', person_id: '' }],
                })}>添加固定人员</button>
                <button type="button" className="plain" onClick={() => change({
                  targets: [...route.targets ?? [], { kind: 'dynamic_person', field: '', include_actor: false }],
                })}>添加动态人员</button>
                {channels.some(c => c.type === 'nwt' && route.channel_ids.includes(c.id)) &&
                  <button type="button" className="plain" onClick={() => change({
                    targets: [...route.targets ?? [], { kind: 'group_chat', alias: '' }],
                  })}>添加群聊目标</button>}
              </div>
            </fieldset>}
          <div className="route-controls">
            <label className="rule-enable"><input type="checkbox" checked={route.enabled}
              onChange={e => change({ enabled: e.target.checked })} />启用此规则</label>
            <label className="rule-enable"><input type="checkbox" checked={route.stop}
              onChange={e => change({ stop: e.target.checked })} />匹配后停止</label>
          </div>
          <div className="route-controls">
            <button type="button" className="plain" disabled={index === 0} onClick={() => move(index, -1)}>上移</button>
            <button type="button" className="plain" disabled={index === routes.length - 1} onClick={() => move(index, 1)}>下移</button>
            <button type="button" className="plain" onClick={() => edit(routes.filter(item => item.key !== route.key))}>移除</button>
          </div>
        </fieldset>;
      })}
      <div className="route-controls">
        <button type="button" className="plain" disabled={busy} onClick={() => edit([
          ...routes, { ...emptyRoute, conditions: '', key: sequence.current++ },
        ])}>添加路由规则</button>
        <Button busy={busy}>保存路由规则</Button>
      </div>
    </form>
    {notice && <p role="status" className="success">{notice}</p>}
    {error && <p role="alert">{error}</p>}
  </section>
  <RuleSimulation channels={channels} history={history} revision={[routes, pushRule]}
    readDraft={() => ({ rules: readRules(), push_rule: pushRule })} />
  </>;
}

/** 返回推送示例与有序路由表单，无需参数；加载或保存失败在页面显示错误。 */
export function Rules() {
  const [sources, setSources] = useState<Instance[]>([]);
  const [channels, setChannels] = useState<Instance[]>([]);
  const [routes, setRoutes] = useState<Route[]>();
  const [groups, setGroups] = useState<{ alias: string }[]>([]);
  const [people, setPeople] = useState<Person[]>([]);
  const [history, setHistory] = useState<History[]>([]);
  const [templates, setTemplates] = useState<Template[]>([]);
  const [rule, setRule] = useState<PushRule>();
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => {
    Promise.all([api<Instance[]>('admin/sources'), api<Instance[]>('admin/channels'), api<PushRule>('admin/rules/push'),
      api<Route[]>(routePath), api<Template[]>('admin/templates'), api<Person[]>('admin/people'),
      api<History[]>('admin/events'), api<{ alias: string }[]>('admin/group-chats')])
      .then(([sources, channels, rule, routes, templates, people, history, groups]) => {
        setSources(sources);
        setChannels(channels);
        setTemplates(templates);
        setPeople(people);
        setGroups(groups);
        setRule(rule);
        setRoutes(routes);
        setHistory(history);
      }).catch(err => setError(err.message));
  }, []);
  return <><section className="rules">
    <h2>主分支推送</h2>
    {!rule && !error && <Loading>正在读取通知规则…</Loading>}
    {rule && <form onChange={() => { setSaved(false); setError(''); }} onSubmit={async event => {
      event.preventDefault();
      setBusy(true);
      setError('');
      try {
        setRule(await api<PushRule>('admin/rules/push', 'PUT', rule));
        setSaved(true);
      } catch (err) { setError((err as Error).message); }
      finally { setBusy(false); }
    }}>
      <label>事件源实例<select required={rule.enabled} value={rule.source_id} disabled={busy}
        onChange={e => setRule({ ...rule, source_id: e.target.value })}>
        <option value="">请选择 Gitea 事件源</option>
        {sources.filter(s => s.type === 'gitea').map(s => <option key={s.id} value={s.id}>{s.name}{!s.enabled && '（已停用）'}</option>)}
      </select></label>
      <label>仓库全名<input required={rule.enabled} value={rule.repository} disabled={busy} placeholder="组织名/仓库名"
        onChange={e => setRule({ ...rule, repository: e.target.value })} /></label>
      <label>分支名称<input required={rule.enabled} value={rule.branch} disabled={busy} placeholder="main"
        onChange={e => setRule({ ...rule, branch: e.target.value })} /></label>
      <label>出站实例<select required={rule.enabled} value={rule.channel_id} disabled={busy}
        onChange={e => setRule({ ...rule, channel_id: e.target.value })}>
        <option value="">请选择 Webhook 实例</option>
        {channels.filter(c => c.type === 'webhook').map(c => <option key={c.id} value={c.id}>{c.name}{!c.enabled && '（已停用）'} · {c.url}</option>)}
      </select></label>
      <label>消息模板<select value={rule.template_id || ''} disabled={busy}
        onChange={e => setRule({ ...rule, template_id: e.target.value })}>
        <option value="">自动选择</option>
        {templates.filter(t => !t.event_type).map(t => <option key={t.id} value={t.id}>{t.name}</option>)}
      </select></label>
      <label className="rule-enable"><input type="checkbox" checked={rule.enabled} disabled={busy}
        onChange={e => setRule({ ...rule, enabled: e.target.checked })} />启用规则</label>
      <Button busy={busy}>保存规则</Button>
    </form>}
    {saved && <p role="status" className="success">规则已保存</p>}
    {error && <p role="alert">{error}</p>}
  </section>
  {routes && rule && <OrderedRules sources={sources} channels={channels} templates={templates} people={people} groups={groups}
    initial={routes} pushRule={rule} history={history} />}
  </>;
}
