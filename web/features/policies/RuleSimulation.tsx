// 从编辑器草稿和所选事件试算路由，明确区分正式预测与真实测试发送。
import { ScanLine } from 'lucide-react';
import { PanelHeading } from '../../shared/ui/workspace';
import { Button } from '../../shared/ui/controls';
import { TestSend } from './TestSend';
import type { History, Instance, SimulationDraft } from './ruleTypes';
import { useRuleSimulation } from './useRuleSimulation';

/** 用 readDraft 取得未保存表单和 revision 比对预览时效；展示 history 与 channels，错误原地显示。 */
export function RuleSimulation({ channels, history, readDraft, revision }: {
  channels: Instance[]; history: History[]; readDraft: () => SimulationDraft; revision: object;
}) {
  const { sample, eventText, taskIndex, current, busy, error, changeSample, changeEventText, selectTask, simulate } =
    useRuleSimulation(readDraft, revision);

  return <section aria-label="规则模拟" className="desk-panel rules rule-simulation">
    <PanelHeading title="规则模拟" icon={ScanLine} />
    <form onSubmit={event => { event.preventDefault(); void simulate(); }}>
      <label>模拟数据<select value={sample} onChange={e => changeSample(e.target.value)}>
        <option value="">请选择</option>
        <option value="paste">粘贴事件 JSON</option>
        {history.map(item => <option key={item.trace_id} value={item.trace_id}>
          {new Date(item.received_at).toLocaleString('zh-CN')} · {item.repository || item.type} · {item.trace_id.slice(0, 8)}
        </option>)}
      </select></label>
      {sample === 'paste' && <label>事件 JSON<textarea className="workspace-code" rows={5} required spellCheck={false} value={eventText}
        placeholder={'{"source_id":"事件源实例 ID","event_id":"demo-1","type":"build.failed","data":{}}'}
        onChange={e => changeEventText(e.target.value)} /></label>}
      <Button busy={busy} disabled={!sample}>模拟规则</Button>
    </form>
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
