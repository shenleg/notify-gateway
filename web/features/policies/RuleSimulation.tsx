// 用当前事件源的历史事件试算规则草稿，明确区分模拟与实际测试发送。
import { ScanLine } from 'lucide-react';
import { PanelHeading } from '../../shared/ui/workspace';
import { Button } from '../../shared/ui/controls';
import { TestSend } from './TestSend';
import type { Instance } from './ruleTypes';
import { useRuleHistory, type useRuleSimulation } from './useRuleSimulation';

/** 展示 source 的历史事件、模拟状态和显式测试发送操作；历史读取或模拟失败时原地显示错误。 */
export function RuleSimulation({ source, channels, simulation }: {
  source: Instance; channels: Instance[]; simulation: ReturnType<typeof useRuleSimulation>;
}) {
  const { history, historyError } = useRuleHistory(source.id);
  const { sample, eventText, taskIndex, current, busy, error, changeSample, changeEventText, selectTask, simulate } = simulation;

  return <section aria-label="规则模拟" className="desk-panel rules rule-simulation">
    <PanelHeading title="规则模拟" icon={ScanLine} description={`使用「${source.name}」的事件试算，不会实际发送。`} />
    <form onSubmit={event => { event.preventDefault(); void simulate(); }}>
      <label>模拟数据<select value={sample} onChange={e => changeSample(e.target.value)}>
        <option value="">{!history && !historyError ? '正在读取历史事件…' : '请选择'}</option>
        <option value="paste">粘贴事件 JSON</option>
        {history?.map(item => <option key={item.trace_id} value={item.trace_id}>
          {new Date(item.received_at).toLocaleString('zh-CN')} · {item.repository || item.type} · {item.trace_id.slice(0, 8)}
        </option>)}
      </select></label>
      {sample === 'paste' && <label>事件 JSON<textarea className="workspace-code" rows={5} required spellCheck={false} value={eventText}
        placeholder={JSON.stringify({ source_id: source.id, event_id: 'demo-1', type: 'build.failed', data: {} })}
        onChange={e => changeEventText(e.target.value)} /></label>}
      <Button busy={busy} disabled={!sample}>模拟规则</Button>
    </form>
    {historyError && <p role="alert">读取历史事件失败：{historyError}</p>}
    {history?.length === 0 && <p className="text-xs text-muted">此事件源暂无历史事件，可粘贴事件 JSON 试算。</p>}
    {error && <p role="alert">{error}</p>}
    {current && <div role="region" aria-label="模拟结果" className="simulation-results">
      {current.plan.results.length ? <ul>{current.plan.results.map(item => <li key={item.rule_id}>
        {item.rule_id}：{item.reason}
      </li>)}</ul> : <p>{current.plan.reason}</p>}
      {current.plan.tasks.map((task, index) => <div className="template-result workspace-code" key={index}>
        <h3>{channels.find(channel => channel.id === task.channel_id)?.name || task.channel_id} · {task.rule_id}</h3>
        <div>{task.target_kind ? `${task.target_kind === 'group' ? '群聊' : '单聊'} ${task.target_id} · ` : ''}{task.address}</div>
        {task.subject && <strong>{task.subject}</strong>}
        <div>{task.message}</div>
      </div>)}
      {current.plan.tasks.length > 1 && <label>测试内容<select value={taskIndex} onChange={e => selectTask(Number(e.target.value))}>
        {current.plan.tasks.map((task, index) => <option key={index} value={index}>消息 {index + 1} · {task.rule_id}</option>)}
      </select></label>}
      {!!current.plan.tasks.length && <TestSend key={taskIndex} instances={channels}
        send={current.sendTest} />}
    </div>}
  </section>;
}
