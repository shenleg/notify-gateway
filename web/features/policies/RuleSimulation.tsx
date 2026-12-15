// 从编辑器草稿和所选事件试算路由，明确区分正式预测与真实测试发送。
import { useRef, useState } from 'react';
import { api } from '../../shared/api/api';
import { TestSend } from './TestSend';
import { Button } from '../../shared/ui/controls';

type Instance = { id: string; name: string; type: string; enabled: boolean; url?: string };
type History = { trace_id: string; type: string; repository?: string; received_at: string };
type Plan = {
  reason: string; results: { rule_id: string; reason: string }[];
  tasks: { rule_id: string; channel_id: string; address: string; target_kind?: string; target_id?: string; message: string; subject?: string }[];
};

/** 用 readDraft 取得未保存表单和 revision 比对预览时效；展示 history 与 channels，错误原地显示。 */
export function RuleSimulation({ channels, history, readDraft, revision }: {
  channels: Instance[]; history: History[]; readDraft: () => object; revision: readonly [object, object];
}) {
  const [sample, setSample] = useState('');
  const [eventText, setEventText] = useState('');
  const [taskIndex, setTaskIndex] = useState(0);
  const [preview, setPreview] = useState<{ input: object; plan: Plan; revision: typeof revision }>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const generation = useRef(0);
  // 比较草稿对象身份，保存或编辑后的旧结果不能继续用来发送测试消息。
  const current = preview && preview.revision[0] === revision[0] && preview.revision[1] === revision[1]
    ? preview : undefined;

  function clear() {
    setPreview(undefined);
    setTaskIndex(0);
    setError('');
    generation.current++;
  }

  return <section aria-label="规则模拟" className="rules rule-simulation">
    <h2>规则模拟</h2>
    <form onSubmit={async event => {
      event.preventDefault();
      clear();
      const requested = generation.current;
      setBusy(true);
      try {
        const draft = readDraft();
        let data: object;
        if (sample === 'paste') {
          try { data = { event: JSON.parse(eventText) }; }
          catch { throw new Error('事件 JSON 格式错误'); }
        } else { data = { trace_id: sample }; }
        const input = { ...draft, ...data };
        const plan = await api<Plan>('admin/rules/simulate', 'POST', input);
        if (requested === generation.current) setPreview({ input, plan, revision });
      } catch (err) { if (requested === generation.current) setError((err as Error).message); }
      finally { setBusy(false); }
    }}>
      <label>模拟数据<select value={sample} onChange={e => { setSample(e.target.value); clear(); }}>
        <option value="">请选择</option>
        <option value="paste">粘贴事件 JSON</option>
        {history.map(item => <option key={item.trace_id} value={item.trace_id}>
          {new Date(item.received_at).toLocaleString('zh-CN')} · {item.repository || item.type} · {item.trace_id.slice(0, 8)}
        </option>)}
      </select></label>
      {sample === 'paste' && <label>事件 JSON<textarea rows={5} required spellCheck={false} value={eventText}
        placeholder={'{"source_id":"事件源实例 ID","event_id":"demo-1","type":"gitea.push","data":{}}'}
        onChange={e => { setEventText(e.target.value); clear(); }} /></label>}
      <Button busy={busy} disabled={!sample}>模拟规则</Button>
    </form>
    {error && <p role="alert">{error}</p>}
    {current && <div role="region" aria-label="模拟结果" className="simulation-results">
      {current.plan.results.length ? <ul>{current.plan.results.map(item => <li key={item.rule_id}>
        {item.rule_id}：{item.reason}
      </li>)}</ul> : <p>{current.plan.reason}</p>}
      {current.plan.tasks.map((task, index) => <div className="template-result" key={index}>
        <h3>{channels.find(channel => channel.id === task.channel_id)?.name || task.channel_id} · {task.rule_id}</h3>
        <div>{task.target_kind ? `${task.target_kind === 'group' ? '群聊' : '单聊'} ${task.target_id} · ` : ''}{task.address}</div>
        {task.subject && <strong>{task.subject}</strong>}
        <div>{task.message}</div>
      </div>)}
      {current.plan.tasks.length > 1 && <label>测试内容<select value={taskIndex} onChange={e => setTaskIndex(Number(e.target.value))}>
        {current.plan.tasks.map((task, index) => <option key={index} value={index}>消息 {index + 1} · {task.rule_id}</option>)}
      </select></label>}
      {!!current.plan.tasks.length && <TestSend key={taskIndex} instances={channels} path="admin/rules/test"
        payload={{ ...current.input, task_index: taskIndex }} />}
    </div>}
  </section>;
}
