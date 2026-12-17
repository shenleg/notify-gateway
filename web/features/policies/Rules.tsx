// 组织路由规则流水线、独立设置抽屉、整表保存与草稿模拟。
import { ListOrdered, Plus } from 'lucide-react';
import { useState } from 'react';
import { PanelHeading } from '../../shared/ui/workspace';
import { Button, Empty, Loading } from '../../shared/ui/controls';
import { RuleExamples } from './GiteaExamples';
import { RulePipeline } from './RulePipeline';
import { RuleSettings } from './RuleSettings';
import { RuleSimulation } from './RuleSimulation';
import { loadRulePage } from './ruleRequests';
import { useOrderedRules, useRuleEditor } from './useRuleEditor';

function OrderedRules({ sources, channels, templates, people, groups, routes: initial, history }: Awaited<ReturnType<typeof loadRulePage>>) {
  const editor = useOrderedRules(initial, templates, channels);
  const { routes, busy, notice, error } = editor;
  const [selected, setSelected] = useState<number>();
  const index = routes.findIndex(route => route.key === selected);
  const route = routes[index];

  return <div className="workspace-split rule-workspace">
    <section className="desk-panel rules">
      <PanelHeading title="路由规则" icon={ListOrdered}
        description="从上到下匹配；命中标为「匹配后停止」的规则才会跳过后续规则。"
        actions={<Button type="button" variant="secondary" disabled={busy} onClick={() => setSelected(editor.add())}>
          <Plus aria-hidden="true" />添加路由规则</Button>} />
      <div className="rule-tools">
        <RuleExamples templates={templates} add={example => setSelected(editor.addExample(example))} disabled={busy} />
      </div>
      {!routes.length ? <Empty>暂无路由规则。添加一条规则后，选择事件源、事件类型和投递渠道。</Empty>
        : <RulePipeline routes={routes} sources={sources} busy={busy} onMove={editor.move} onOpen={setSelected} />}
      <div className="rule-save">
        <span>{routes.length} 条规则{routes.length > 0 && ' · 拖动排序，双击打开设置'}</span>
        <Button type="button" busy={busy} onClick={() => void editor.save()}>保存路由规则</Button>
      </div>
      {notice && <p role="status" className="success">{notice}</p>}
      {error && <p role="alert">{error}</p>}
    </section>
    <RuleSimulation channels={channels} history={history} revision={routes}
      readDraft={() => ({ rules: editor.readRules() })} />
    {route && <RuleSettings route={route} index={index} sources={sources} people={people} groups={groups}
      editor={editor} onClose={() => setSelected(undefined)} />}
  </div>;
}

/** 展示路由流水线和规则模拟；加载失败时在页面显示错误。 */
export function Rules() {
  const { data, error } = useRuleEditor();
  if (error) return <p role="alert">{error}</p>;
  if (!data) return <Loading>正在读取通知规则…</Loading>;
  return <OrderedRules {...data} />;
}
