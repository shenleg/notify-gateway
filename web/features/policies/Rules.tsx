// 在同一页按事件源切换路由流水线，保留跨来源草稿并统一保存。
import { ListOrdered, Plus } from 'lucide-react';
import { useState } from 'react';
import { PanelHeading } from '../../shared/ui/workspace';
import { Button, Empty, Loading } from '../../shared/ui/controls';
import { RuleExamples } from './GiteaExamples';
import { RulePipeline } from './RulePipeline';
import { RuleSettings } from './RuleSettings';
import { RuleSimulation } from './RuleSimulation';
import type { loadRulePage } from './ruleRequests';
import type { Draft, Instance, RuleTemplate } from './ruleTypes';
import { useOrderedRules, useRuleEditor } from './useRuleEditor';
import { useRuleSimulation } from './useRuleSimulation';

function SourceRules({ source, current, editor, templates, channels, onOpen }: {
  source?: Instance; current: Draft[]; editor: ReturnType<typeof useOrderedRules>;
  templates: RuleTemplate[]; channels: Instance[]; onOpen: (key: number) => void;
}) {
  const sourceId = source?.id ?? '';
  const { routes, busy } = editor;
  const simulation = useRuleSimulation(sourceId, () => ({ rules: editor.readRules(current) }), routes);
  return <div className="workspace-split rule-workspace">
    <section className="desk-panel rules">
      <PanelHeading title="路由规则" icon={ListOrdered}
        description={source && '按当前事件源内的顺序匹配；命中「匹配后停止」会跳过后续规则。'}
        actions={source && <Button type="button" variant="secondary" disabled={busy} onClick={() => onOpen(editor.add(sourceId))}>
          <Plus aria-hidden="true" />添加路由规则</Button>} />
      {source ? <>
        <div className="rule-tools">
          <RuleExamples templates={templates} sourceType={source.type} add={example => onOpen(editor.addExample(sourceId, example))} disabled={busy} />
        </div>
        {current.length ? <>
          <RulePipeline routes={current} busy={busy} results={simulation.current?.plan.results}
            onMove={(from, to) => editor.move(sourceId, from, to)} onOpen={onOpen} />
          <p className="rule-order-hint">拖动排序，双击打开设置</p>
        </> : <Empty>此事件源暂无路由规则。可添加规则或从示例创建。</Empty>}
      </> : <Empty>请先到「事件源」添加接入实例，再配置通知规则。</Empty>}
    </section>
    {source && <RuleSimulation source={source} channels={channels} simulation={simulation} />}
  </div>;
}

function OrderedRules({ sources, channels, templates, people, groups, routes: initial }: Awaited<ReturnType<typeof loadRulePage>>) {
  const editor = useOrderedRules(initial, templates, channels);
  const { routes, dirtySources, busy, notice, issue } = editor;
  const [sourceId, setSourceId] = useState(initial[0]?.source_id ?? sources[0]?.id ?? '');
  const [selected, setSelected] = useState<number>();
  const source = sources.find(item => item.id === sourceId);
  const current = editor.groups.get(sourceId) ?? [];
  const route = routes.find(item => item.key === selected);
  const index = route ? editor.groups.get(route.source_id)!.indexOf(route) : -1;
  const invalid = issue?.route;
  const invalidPosition = invalid ? (editor.groups.get(invalid.source_id)?.indexOf(invalid) ?? -1) + 1 : 0;
  const invalidSource = invalid && sources.find(item => item.id === invalid.source_id);

  function closeSettings() {
    if (route) setSourceId(route.source_id);
    setSelected(undefined);
  }

  return <>
    <div className="rule-source-bar">
      <label>事件源<select value={sourceId} disabled={!sources.length || busy} onChange={event => setSourceId(event.target.value)}>
        {!sources.length && <option value="">暂无事件源</option>}
        {sources.map(item => <option key={item.id} value={item.id}>
          {item.name}（{editor.groups.get(item.id)?.length ?? 0} 条{!item.enabled && '，已停用'}{dirtySources.includes(item.id) && '，未保存'}）
        </option>)}
      </select></label>
      <div className="rule-save">
        <span role="status" className={notice ? 'success' : undefined}>{notice || (dirtySources.length
          ? `${dirtySources.length} 个事件源有未保存修改` : '暂无未保存修改')}</span>
        <Button type="button" busy={busy} disabled={!dirtySources.length} onClick={() => void editor.save()}>保存所有规则</Button>
      </div>
    </div>
    {issue && <div className="rule-save-issue">
      <p role="alert">{invalidPosition ? `${invalidSource?.name ?? invalid?.source_id} · 第 ${invalidPosition} 条规则：` : ''}{issue.message}</p>
      {invalid && <Button type="button" variant="secondary" onClick={() => {
        setSourceId(invalid.source_id);
        setSelected(invalid.key);
      }}>定位规则</Button>}
    </div>}
    <SourceRules key={sourceId} source={source} current={current} editor={editor}
      templates={templates} channels={channels} onOpen={setSelected} />
    {route && <RuleSettings route={route} index={index} sources={sources} people={people} groups={groups}
      editor={editor} onClose={closeSettings} />}
  </>;
}

/** 展示按事件源切换的规则流水线和规则模拟；加载失败时在页面显示错误。 */
export function Rules() {
  const { data, error } = useRuleEditor();
  if (error) return <p role="alert">{error}</p>;
  if (!data) return <Loading>正在读取通知规则…</Loading>;
  return <OrderedRules {...data} />;
}
