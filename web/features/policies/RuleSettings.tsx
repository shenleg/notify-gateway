// 路由规则的详情抽屉；字段直接编辑页面草稿，不单独提交到服务端。
import { Button } from '../../shared/ui/controls';
import { Drawer } from '../../shared/ui/overlays';
import type { Draft, Instance, Person, Target } from './ruleTypes';
import type { useOrderedRules } from './useRuleEditor';

type Editor = ReturnType<typeof useOrderedRules>;

/** 编辑 route 的草稿字段；onClose 关闭设置且保留草稿，正式保存由流水线页面执行。 */
export function RuleSettings({ route, index, sources, people, groups, editor, onClose }: {
  route: Draft; index: number; sources: Instance[]; people: Person[]; groups: { alias: string }[];
  editor: Editor; onClose: () => void;
}) {
  const change = (values: Partial<Draft>) => editor.change(route.key, values);
  const choices = editor.choicesFor(route);
  const idError = editor.ruleIdError(route);
  return <Drawer open title={`第 ${index + 1} 条规则设置`} closeLabel="关闭设置" onClose={onClose}>
    <fieldset className="rule-settings" disabled={editor.busy}>
      <legend className="sr-only">第 {index + 1} 条规则</legend>
      <p className="rule-settings-note">修改保留在草稿中，点击「保存所有规则」后生效。</p>
      <div className="route-fields">
        <div className="grid content-start gap-1">
          <label>规则名称<input value={route.name ?? ''} maxLength={128} aria-describedby="rule-name-hint"
            onChange={e => change({ name: e.target.value })} /></label>
          <small id="rule-name-hint">可重名；留空时显示规则标识。</small>
        </div>
        <div className="grid content-start gap-1">
          <div className="flex items-baseline gap-1">
            <label htmlFor="rule-id">规则标识</label>{' '}
            <span aria-hidden="true" className="text-xs font-normal text-muted">必填</span>
          </div>
          <input id="rule-id" required value={route.id} maxLength={128} onChange={e => change({ id: e.target.value })}
            aria-invalid={!!idError || undefined} aria-describedby={idError ? 'rule-id-error' : undefined} />
          {idError && <p id="rule-id-error" role="alert" className="m-0">{idError}</p>}
        </div>
        <label>规则来源<select required value={route.source_id} onChange={e => change({ source_id: e.target.value })}>
          {sources.map(s => <option key={s.id} value={s.id}>{s.name}{!s.enabled && '（已停用）'}</option>)}
        </select></label>
        <div className="grid content-start gap-1">
          <div className="flex items-baseline gap-1">
            <label htmlFor="rule-event-type">事件类型</label>{' '}
            <span aria-hidden="true" className="text-xs font-normal text-muted">必填</span>
          </div>
          <input id="rule-event-type" required value={route.event_type} placeholder="build.failed"
            onChange={e => change({ event_type: e.target.value })} />
        </div>
        <label>消息模板<select value={route.template_id} onChange={e => change({ template_id: e.target.value })}>
          <option value="">按事件类型选用默认模板</option>
          {choices.templates.map(t => <option key={t.id} value={t.id}>{t.name}</option>)}
        </select></label>
      </div>
      {editor.issue?.route?.key === route.key && editor.issue.message !== idError && <p role="alert">{editor.issue.message}</p>}
      <label>组合条件（JSON）<textarea rows={4} spellCheck={false} value={route.conditions}
        onChange={e => change({ conditions: e.target.value })} /></label>
      <details className="route-help">
        <summary>组合条件写法</summary>
        <p>留空表示不过滤。用 <code>all</code>、<code>any</code>、<code>not</code> 组合条件，可用点号读取嵌套字段。</p>
        <p>比较：<code>eq</code>、<code>ne</code>、<code>gt</code>、<code>gte</code>、<code>lt</code>、<code>lte</code>；集合：<code>in</code>、<code>contains</code>；正则：<code>regex</code>。</p>
        <pre>{'{"not": {"field": "actor", "op": "regex", "value": "-bot$"}}'}</pre>
      </details>
      <fieldset className="route-channels">
        <legend>投递渠道实例</legend>
        {choices.channels.map(c => <label className="rule-enable" key={c.id}>
          <input type="checkbox" checked={route.channel_ids.includes(c.id)} onChange={e => editor.toggleChannel(route, c.id, e.target.checked)} />{c.name}{!c.enabled && '（已停用）'}
        </label>)}
        {!choices.channels.length && <p>{choices.channelType === 'smtp' ? '请先配置邮件渠道。' : '请先配置投递渠道。'}</p>}
      </fieldset>
      <fieldset className="route-channels">
        <legend>通知目标</legend>
        {!route.channel_ids.length && <p className="m-0">先选择投递渠道，再查看或配置通知目标。</p>}
        {!!choices.fixedChannels.length && <>
          <dl className="grid gap-2 text-sm">
            {choices.fixedChannels.map(channel => <div key={channel.id}>
              <dt>{channel.name}{!channel.enabled && '（已停用）'}</dt>
              <dd><code>{channel.settings?.address ?? channel.url}</code></dd>
            </div>)}
          </dl>
          <p className="m-0">接收地址由投递渠道配置，在「投递渠道」中修改。</p>
        </>}
        {choices.usesPeople && !route.targets?.length && <p className="m-0">请添加人员{choices.allowGroup ? '或群聊' : ''}作为通知目标。</p>}
        {!choices.usesPeople && !!route.targets?.length && <p className="m-0">当前未选择邮件或内网通渠道，以下目标不会用于投递。</p>}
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
        {(choices.usesPeople || !!route.targets?.length) && <div className="route-controls">
          <button type="button" className="plain" onClick={() => editor.addTarget(route, 'fixed_person')}>添加固定人员</button>
          <button type="button" className="plain" onClick={() => editor.addTarget(route, 'dynamic_person')}>添加动态人员</button>
          {choices.allowGroup &&
            <button type="button" className="plain" onClick={() => editor.addTarget(route, 'group_chat')}>添加群聊目标</button>}
        </div>}
      </fieldset>
      <div className="route-controls">
        <label className="rule-enable"><input type="checkbox" checked={route.enabled}
          onChange={e => change({ enabled: e.target.checked })} />启用此规则</label>
        <label className="rule-enable"><input type="checkbox" checked={route.stop}
          onChange={e => change({ stop: e.target.checked })} />匹配后停止</label>
      </div>
      <div className="route-controls rule-settings-actions">
        <Button type="button" variant="ghost" onClick={() => { editor.remove(route.key); onClose(); }}>移除规则</Button>
        <Button type="button" onClick={onClose}>完成编辑</Button>
      </div>
    </fieldset>
  </Drawer>;
}
