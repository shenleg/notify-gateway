// 管理首登推送示例与有序路由规则；凭据仍由事件源和投递渠道页面维护。
import { Button, Empty, Loading } from '../../shared/ui/controls';
import { GiteaExamples } from './GiteaExamples';
import { RuleSimulation } from './RuleSimulation';
import type { Draft, History, Instance, Person, PushRule, Route, RuleTemplate, Target } from './ruleTypes';
import { useOrderedRules, useRuleEditor } from './useRuleEditor';

function OrderedRules({ sources, channels, templates, people, groups, initial, pushRule, history }: {
  sources: Instance[]; channels: Instance[]; templates: RuleTemplate[]; people: Person[]; groups: { alias: string }[];
  initial: Route[]; pushRule: PushRule; history: History[];
}) {
  const editor = useOrderedRules(initial, templates, channels);
  const { routes, busy, notice, error } = editor;

  return <><section className="rules">
    <h2>路由规则</h2>
    <p>按列表顺序匹配。已启用的主分支推送示例先执行。</p>
    <details className="route-help">
      <summary>组合条件写法</summary>
      <p>留空表示不过滤。用 <code>all</code>、<code>any</code>、<code>not</code> 组合条件，可用点号读取嵌套字段。</p>
      <p>比较：<code>eq</code>、<code>ne</code>、<code>gt</code>、<code>gte</code>、<code>lt</code>、<code>lte</code>；集合：<code>in</code>、<code>contains</code>；正则：<code>regex</code>。</p>
      <pre>{'{"not": {"field": "actor", "op": "regex", "value": "-bot$"}}'}</pre>
    </details>
    <form onSubmit={event => { event.preventDefault(); void editor.save(); }}>
      <GiteaExamples templates={templates} add={editor.addExample} />
      {!routes.length && <Empty>暂无路由规则，可添加规则或从示例开始。</Empty>}
      {routes.map((route, index) => {
        const change = (values: Partial<Draft>) => editor.change(route.key, values);
        const choices = editor.choicesFor(route);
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
              {choices.templates.map(t => <option key={t.id} value={t.id}>{t.name}</option>)}
            </select></label>
          </div>
          <label>组合条件（JSON）<textarea rows={4} spellCheck={false} value={route.conditions}
            onChange={e => change({ conditions: e.target.value })} /></label>
          <fieldset className="route-channels">
            <legend>投递渠道实例</legend>
            {choices.channels.map(c => <label className="rule-enable" key={c.id}>
              <input type="checkbox" checked={route.channel_ids.includes(c.id)} onChange={e => editor.toggleChannel(route, c.id, e.target.checked)} />{c.name}{!c.enabled && '（已停用）'}
            </label>)}
            {!choices.channels.length && <p>{choices.channelType === 'smtp' ? '请先配置邮件渠道。' : '请先配置投递渠道。'}</p>}
          </fieldset>
          {choices.showTargets &&
            <fieldset className="route-channels">
              <legend>通知目标</legend>
              {(route.targets ?? []).map((target, i) => {
                const update = (value: Target) => editor.updateTarget(route, i, value);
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
                  <button type="button" className="plain" onClick={() => editor.removeTarget(route, i)}>移除目标</button>
                </div>;
              })}
              <div className="route-controls">
                <button type="button" className="plain" onClick={() => editor.addTarget(route, 'fixed_person')}>添加固定人员</button>
                <button type="button" className="plain" onClick={() => editor.addTarget(route, 'dynamic_person')}>添加动态人员</button>
                {choices.allowGroup &&
                  <button type="button" className="plain" onClick={() => editor.addTarget(route, 'group_chat')}>添加群聊目标</button>}
              </div>
            </fieldset>}
          <div className="route-controls">
            <label className="rule-enable"><input type="checkbox" checked={route.enabled}
              onChange={e => change({ enabled: e.target.checked })} />启用此规则</label>
            <label className="rule-enable"><input type="checkbox" checked={route.stop}
              onChange={e => change({ stop: e.target.checked })} />匹配后停止</label>
          </div>
          <div className="route-controls">
            <button type="button" className="plain" disabled={index === 0} onClick={() => editor.move(index, -1)}>上移</button>
            <button type="button" className="plain" disabled={index === routes.length - 1} onClick={() => editor.move(index, 1)}>下移</button>
            <button type="button" className="plain" onClick={() => editor.remove(route.key)}>移除</button>
          </div>
        </fieldset>;
      })}
      <div className="route-controls">
        <button type="button" className="plain" disabled={busy} onClick={editor.add}>添加路由规则</button>
        <Button busy={busy}>保存路由规则</Button>
      </div>
    </form>
    {notice && <p role="status" className="success">{notice}</p>}
    {error && <p role="alert">{error}</p>}
  </section>
  <RuleSimulation channels={channels} history={history} revision={[routes, pushRule]}
    readDraft={() => ({ rules: editor.readRules(), push_rule: pushRule })} />
  </>;
}

/** 返回推送示例与有序路由表单，无需参数；加载或保存失败在页面显示错误。 */
export function Rules() {
  const { data, pushChoices, rule, busy, saved, error, changePushRule, savePush } = useRuleEditor();
  return <><section className="rules">
    <h2>主分支推送</h2>
    {!rule && !error && <Loading>正在读取通知规则…</Loading>}
    {rule && <form onSubmit={event => { event.preventDefault(); void savePush(); }}>
      <label>事件源实例<select required={rule.enabled} value={rule.source_id} disabled={busy}
        onChange={e => changePushRule({ source_id: e.target.value })}>
        <option value="">请选择 Gitea 事件源</option>
        {pushChoices.sources.map(s => <option key={s.id} value={s.id}>{s.name}{!s.enabled && '（已停用）'}</option>)}
      </select></label>
      <label>仓库全名<input required={rule.enabled} value={rule.repository} disabled={busy} placeholder="组织名/仓库名"
        onChange={e => changePushRule({ repository: e.target.value })} /></label>
      <label>分支名称<input required={rule.enabled} value={rule.branch} disabled={busy} placeholder="main"
        onChange={e => changePushRule({ branch: e.target.value })} /></label>
      <label>出站实例<select required={rule.enabled} value={rule.channel_id} disabled={busy}
        onChange={e => changePushRule({ channel_id: e.target.value })}>
        <option value="">请选择 Webhook 实例</option>
        {pushChoices.channels.map(c => <option key={c.id} value={c.id}>{c.name}{!c.enabled && '（已停用）'} · {c.url}</option>)}
      </select></label>
      <label>消息模板<select value={rule.template_id || ''} disabled={busy}
        onChange={e => changePushRule({ template_id: e.target.value })}>
        <option value="">自动选择</option>
        {pushChoices.templates.map(t => <option key={t.id} value={t.id}>{t.name}</option>)}
      </select></label>
      <label className="rule-enable"><input type="checkbox" checked={rule.enabled} disabled={busy}
        onChange={e => changePushRule({ enabled: e.target.checked })} />启用规则</label>
      <Button busy={busy}>保存规则</Button>
    </form>}
    {saved && <p role="status" className="success">规则已保存</p>}
    {error && <p role="alert">{error}</p>}
  </section>
  {data && rule && <OrderedRules sources={data.sources} channels={data.channels} templates={data.templates}
    people={data.people} groups={data.groups} initial={data.routes} pushRule={rule} history={data.history} />}
  </>;
}
