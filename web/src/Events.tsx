// 从事件处理记录按追踪 ID 展开通知、投递任务和实际尝试。
import { useEffect, useState } from 'react';
import { api } from './api';

type RecordEntry = {
  source_id: string; event_id: string; trace_id: string; type: string;
  received_at: string; actor: string | null; repository?: string; branch?: string | null;
  status: string; reason: string | null; duplicates: number;
  rule_results?: { rule_id: string; status: string; reason: string }[];
  data: { ref?: string; before?: string; after?: string; head_commit?: { timestamp?: string } };
};

type Delivery = {
  notification_id: string; delivery_id: string; channel_id: string; address: string;
  message: string; status: string; created_at: string; next_retry_at: string | null;
  recovery_status?: string | null;
  attempts: { id: number; started_at: string; finished_at: string | null; status: string;
    detail: string | null; http_status: number | null }[];
};
const ruleOutcomes: Record<string, string> = {
  matched: '已匹配', unmatched: '未匹配', filtered: '已过滤', stopped: '匹配后停止',
};
const eventOutcomes: Record<string, string> = { ...ruleOutcomes, recovery_hold: '恢复后待核对' };
const outcomes: Record<string, string> = {
  pending: '待发送', sending: '发送中', success: '发送成功', unknown: '结果未知',
  permanent: '永久失败', temporary: '暂时失败', connection_error: '连接失败', failed: '最终失败',
  cancelled: '已取消', recovery_hold: '恢复后待核对',
};

type ReplayPreview = {
  preview_token: string; reason: string;
  tasks: { channel_id: string; address: string; message: string; subject: string | null; potential_duplicate: boolean }[];
};
type ReplayRun = { id: string; confirmed_at: string; actor: string; reason: string; delivery_ids: string[] };

function Replay({ entry, onConfirmed }: { entry: RecordEntry; onConfirmed: () => void }) {
  const [preview, setPreview] = useState<ReplayPreview>();
  const [runs, setRuns] = useState<ReplayRun[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const path = `admin/events/${encodeURIComponent(entry.trace_id)}/replay`;
  useEffect(() => {
    api<ReplayRun[]>(path).then(setRuns).catch(err => setError(err.message));
  }, [path]);
  async function start() {
    setBusy(true);
    setError('');
    setNotice('');
    try { setPreview(await api<ReplayPreview>(path + '/preview', 'POST')); }
    catch (err) { setError((err as Error).message); }
    finally { setBusy(false); }
  }
  async function confirm() {
    if (!preview || busy) return;
    setBusy(true);
    setError('');
    try {
      const result = await api<{ delivery_ids: string[] }>(path + '/confirm', 'POST', {
        preview_token: preview.preview_token,
      });
      setPreview(undefined);
      setNotice(`已创建 ${result.delivery_ids.length} 个新投递任务`);
      onConfirmed();
      setRuns(await api<ReplayRun[]>(path));
    } catch (err) { setError((err as Error).message); }
    finally { setBusy(false); }
  }
  return <>
    {error && <p role="alert">{error}</p>}
    {notice && <p role="status">{notice}</p>}
    {preview ? <section aria-label="重放预览" className="delivery">
      <h3>重放预览</h3>
      <p>确认后按当前通知策略创建新任务，不改动原任务。</p>
      <p>{preview.reason}</p>
      {preview.tasks.length === 0 && <p>当前策略没有可创建的投递任务。</p>}
      {preview.tasks.map((task, index) => <dl key={index}>
        <dt>渠道实例</dt><dd>{task.channel_id}</dd>
        <dt>接收地址</dt><dd>{task.address}</dd>
        {task.subject != null && <><dt>消息主题</dt><dd>{task.subject}</dd></>}
        <dt>消息正文</dt><dd className="delivery-message">{task.message}</dd>
        {task.potential_duplicate && <><dt>重复提示</dt><dd>可能重复：已有相同渠道、地址和内容的任务。</dd></>}
      </dl>)}
      <button type="button" className="plain" disabled={busy} onClick={() => { setPreview(undefined); setError(''); }}>取消预览</button>
      {' '}<button type="button" disabled={busy || !preview.tasks.length} onClick={() => void confirm()}>确认重放</button>
    </section> : <button type="button" className="plain" disabled={busy} onClick={() => void start()}>预览重放</button>}
    {!!runs.length && <section aria-label="重放记录" className="delivery">
      <h3>重放记录</h3>
      <ul>{runs.map(run => <li key={run.id}>
        <div>{new Date(run.confirmed_at).toLocaleString('zh-CN')} · {run.actor}</div>
        <div>{run.reason}</div>
        <ul>{run.delivery_ids.map(id => <li key={id}>{id}</li>)}</ul>
      </li>)}</ul>
    </section>}
  </>;
}

function Deliveries({ entry, revision }: { entry: RecordEntry; revision: number }) {
  const [tasks, setTasks] = useState<Delivery[]>();
  const [error, setError] = useState('');
  const [retrying, setRetrying] = useState(false);
  async function retry(task: Delivery) {
    if (!window.confirm(`再次尝试投递 ${task.delivery_id}？原机可能已发送，请先核对接收端记录。`)) return;
    setRetrying(true);
    setError('');
    try {
      await api(`admin/deliveries/${encodeURIComponent(task.delivery_id)}/recovery-retry`, 'POST', { confirm: true });
      setTasks(current => current?.map(item => item.delivery_id === task.delivery_id ?
        { ...item, status: 'pending' } : item));
    } catch (err) { setError((err as Error).message); }
    finally { setRetrying(false); }
  }
  useEffect(() => {
    let disposed = false;
    api<Delivery[]>('admin/deliveries?trace_id=' + encodeURIComponent(entry.trace_id))
      .then(tasks => { if (!disposed) { setTasks(tasks); setError(''); } })
      .catch(err => { if (!disposed) setError(err.message); });
    return () => { disposed = true; };
  }, [entry, revision]);
  if (!tasks) return error ? <p role="alert">{error}</p> : <p>正在加载投递记录…</p>;
  return <>{error && <p role="alert">{error}</p>}{tasks.map(task => <div key={task.delivery_id} className="delivery">
    <h3>投递任务 · {outcomes[task.status] || task.status}</h3>
    {task.recovery_status && <p>备份时：{outcomes[task.recovery_status] || task.recovery_status}。</p>}
    {task.status === 'recovery_hold' && <>
      <p>原机可能已发送，不会自动重发。请按投递标识核对接收端记录。</p>
      <button className="plain" disabled={retrying} onClick={() => void retry(task)}>再次尝试此任务</button>
    </>}
    <dl>
      <dt>通知标识</dt><dd>{task.notification_id}</dd>
      <dt>投递标识</dt><dd>{task.delivery_id}</dd>
      <dt>渠道实例</dt><dd>{task.channel_id}</dd>
      <dt>接收地址</dt><dd>{task.address}</dd>
      <dt>消息正文</dt><dd className="delivery-message">{task.message}</dd>
      <dt>创建时间</dt><dd>{new Date(task.created_at).toLocaleString('zh-CN')}</dd>
      {task.next_retry_at && <>
        <dt>下次重试</dt><dd><time dateTime={task.next_retry_at}>{new Date(task.next_retry_at).toLocaleString('zh-CN')}</time></dd>
      </>}
    </dl>
    {task.attempts.map((attempt, index) => <p key={attempt.id}>
      第 {index + 1} 次尝试 · {new Date(attempt.started_at).toLocaleString('zh-CN')}
      {attempt.finished_at && ` 至 ${new Date(attempt.finished_at).toLocaleString('zh-CN')}`}
      {' · '}{outcomes[attempt.status]}
      {attempt.detail && attempt.detail !== outcomes[attempt.status] && ` · ${attempt.detail}`}
      {attempt.http_status && ` · HTTP ${attempt.http_status}`}
    </p>)}
  </div>)}</>;
}

function EventActions({ entry }: { entry: RecordEntry }) {
  const [revision, setRevision] = useState(0);
  return <>
    {entry.status !== 'recovery_hold' && <Replay entry={entry} onConfirmed={() => setRevision(current => current + 1)} />}
    <Deliveries entry={entry} revision={revision} />
  </>;
}

/** 返回事件列表及业务详情，无需参数；管理接口不可用时保留已加载记录并提示。 */
export function Events() {
  const [entries, setEntries] = useState<RecordEntry[]>([]);
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const [names, setNames] = useState<Record<string, string>>({});
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  async function refresh() {
    setError('');
    setBusy(true);
    try {
      const sources = await api<{ id: string; name: string }[]>('admin/sources');
      setNames(Object.fromEntries(sources.map(source => [source.id, source.name])));
      setEntries(await api<RecordEntry[]>('admin/events'));
    } catch (err) { setError((err as Error).message); }
    finally { setBusy(false); }
  }
  useEffect(() => { void refresh(); }, []);
  return <section className="events">
    <div className="source-heading">
      <h2>最近接收</h2>
      <button className="plain" onClick={refresh} disabled={busy}>刷新事件</button>
    </div>
    {error && <p role="alert">{error}</p>}
    {!error && !busy && !entries.length && <p>暂无事件</p>}
    {entries.map(entry => <article key={entry.trace_id}>
      <div className="source-heading">
        <h3>{entry.repository || entry.type}</h3>
        <span>{eventOutcomes[entry.status] || '待处理'}</span>
      </div>
      <div>{names[entry.source_id] || entry.source_id} · {entry.actor || '未知操作人'}{entry.repository && ` · ${entry.branch || entry.data.ref}`}</div>
      <p>接收于 {new Date(entry.received_at).toLocaleString('zh-CN')} · 重复上报 {entry.duplicates} 次</p>
      <details onToggle={event => {
        const open = event.currentTarget.open;
        setExpanded(previous => ({ ...previous, [entry.trace_id]: open }));
      }}>
        <summary>查看详情</summary>
        <dl>
          {!entry.rule_results?.length && <><dt>处理结果</dt><dd>{entry.reason || '待处理'}</dd></>}
          <dt>事件类型</dt><dd>{entry.type}</dd>
          <dt>追踪 ID</dt><dd>{entry.trace_id}</dd>
          <dt>事件标识</dt><dd>{entry.event_id}</dd>
          <dt>事件源实例</dt><dd>{entry.source_id}</dd>
          {entry.repository ? <>
            <dt>引用</dt><dd>{entry.data.ref}</dd>
            <dt>变更前</dt><dd>{entry.data.before}</dd>
            <dt>变更后</dt><dd>{entry.data.after}</dd>
            <dt>提交时间</dt><dd>{entry.data.head_commit?.timestamp || '未提供'}</dd>
          </> : <><dt>业务字段</dt><dd><pre>{JSON.stringify(entry.data, null, 2)}</pre></dd></>}
        </dl>
        {!!entry.rule_results?.length && <ol className="rule-results" aria-label="规则处理结果">
          {entry.rule_results.map(result => <li key={result.rule_id}>
            <strong>{result.rule_id} · {ruleOutcomes[result.status] || result.status}</strong>
            <div>{result.reason}</div>
          </li>)}
        </ol>}
        {entry.status !== 'pending' && expanded[entry.trace_id] && <EventActions entry={entry} />}
      </details>
    </article>)}
  </section>;
}
