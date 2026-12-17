// 从事件处理记录按追踪 ID 展开通知、投递任务和实际尝试。
import { useEffect, useState } from 'react';
import { api } from '../../shared/api/api';
import { DeliveryRecords } from './DeliveryRecords';
import { eventOutcome, Highlight, RecordControls, RecordFilters, RecordJson, useRecordList } from './RecordFilters';
import { TraceTimeline } from './TraceTimeline';
import { Badge, Button, ListFeedback } from '../../shared/ui/controls';
import { statusTone } from './statusTone';
import { RecordStatus, RecordTime, RecordWorkspace } from './RecordWorkspace';

type RecordEntry = {
  source_id: string; event_id: string; trace_id: string; type: string;
  received_at: string; actor: string | null; repository?: string; branch?: string | null;
  status: string; outcome?: string; reason: string | null; duplicates: number;
  rule_results?: { rule_id: string; status: string; reason: string }[];
  data: { ref?: string; before?: string; after?: string; head_commit?: { timestamp?: string } };
};

const ruleOutcomes: Record<string, string> = {
  matched: '已匹配', unmatched: '未匹配', filtered: '已过滤', stopped: '匹配后停止', closed: '已关闭通知',
};
type ReplayPreview = {
  preview_token: string; reason: string;
  tasks: { channel_id: string; address: string; message: string; subject: string | null; potential_duplicate: boolean;
    target_kind?: 'user' | 'group'; target_id?: string }[];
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
        {task.target_id != null && <><dt>{task.target_kind === 'group' ? '群聊标识' : '个人账号'}</dt><dd>{task.target_id}</dd></>}
        {task.subject != null && <><dt>消息主题</dt><dd>{task.subject}</dd></>}
        <dt>消息正文</dt><dd className="delivery-message">{task.message}</dd>
        {task.potential_duplicate && <><dt>重复提示</dt><dd>可能重复：已有相同渠道、目标和内容的任务。</dd></>}
      </dl>)}
      <button type="button" className="plain" disabled={busy} onClick={() => { setPreview(undefined); setError(''); }}>取消预览</button>
      {' '}<Button type="button" variant="danger" busy={busy} disabled={!preview.tasks.length} onClick={() => void confirm()}>确认重放</Button>
    </section> : <Button type="button" variant="secondary" busy={busy} onClick={() => void start()}>预览重放</Button>}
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


function EventActions({ entry, refresh }: { entry: RecordEntry; refresh: number }) {
  const [revision, setRevision] = useState(0);
  const refreshKey = `${entry.status}:${refresh}:${revision}`;
  return <>
    {!['pending', 'recovery_hold'].includes(entry.status) && <Replay entry={entry} onConfirmed={() => setRevision(current => current + 1)} />}
    <DeliveryRecords traceId={entry.trace_id} revision={refreshKey} />
  </>;
}

/** 返回事件列表及业务详情，无需参数；管理接口不可用时保留已加载记录并提示。 */
export function Events() {
  const list = useRecordList<RecordEntry>('admin/events', { keepRowsOnRefresh: true });
  const [timeline, setTimeline] = useState('');
  const [names, setNames] = useState<Record<string, string>>({});
  const [sourceError, setSourceError] = useState('');
  const [selected, setSelected] = useState<string>();
  const entry = list.rows?.find(row => row.trace_id === selected);
  useEffect(() => {
    api<{ id: string; name: string }[]>('admin/sources')
      .then(sources => setNames(Object.fromEntries(sources.map(source => [source.id, source.name]))))
      .catch(err => setSourceError(err.message));
  }, []);
  const error = list.error || sourceError;
  return <div className="events record-page">
    <RecordFilters onApply={query => { setSelected(undefined); setTimeline(''); list.apply(query); }} />
    <div className="record-toolbar">
      <RecordControls list={{ ...list, setPage: page => { setSelected(undefined); setTimeline(''); list.setPage(page); } }} />
      <Button variant="secondary" busy={list.loading} onClick={list.refresh}>刷新事件</Button>
    </div>
    {error && <p role="alert">{error}</p>}
    <RecordWorkspace label="最近接收" detailTitle="事件详情" selected={entry?.trace_id}
      onSelect={id => setSelected(id === undefined ? undefined : String(id))}
      columns={[{ label: '接收时间', width: 'record-col-time' }, { label: '结果', width: 'record-col-status' },
        { label: '事件源', width: 'record-col-context', className: 'record-secondary' }, { label: '仓库 / 事件类型' }]}
      rows={list.rows?.map(row => ({ id: row.trace_id, label: `查看详情：${row.repository || row.type} ${row.trace_id}`, cells: [
        <RecordTime value={row.received_at} />,
        <RecordStatus tone={statusTone(row.outcome ?? row.status)}>{eventOutcome[row.outcome ?? row.status] ?? row.status}</RecordStatus>,
        <span title={names[row.source_id] || row.source_id}>{names[row.source_id] || row.source_id}</span>,
        <span title={row.repository || row.type}><Highlight text={row.repository || row.type} keyword={list.keyword} /></span>,
      ] }))}
      feedback={<ListFeedback rows={list.rows} error={list.error} loading="正在加载事件记录…" empty="暂无事件" />}
      detail={entry && <>
        <div className="record-detail-summary">
          <h3><Highlight text={entry.repository || entry.type} keyword={list.keyword} /></h3>
          <Badge tone={statusTone(entry.outcome ?? entry.status)}>{eventOutcome[entry.outcome ?? entry.status] ?? entry.status}</Badge>
        </div>
        <p>{names[entry.source_id] || entry.source_id} · {entry.actor || '未知操作人'}{entry.type === 'gitea.push' && (entry.branch || entry.data.ref) && ` · ${entry.branch || entry.data.ref}`}</p>
        <p>接收于 {new Date(entry.received_at).toLocaleString('zh-CN')} · 重复上报 {entry.duplicates} 次</p>
        <button type="button" className="plain" onClick={() => setTimeline(entry.trace_id)}>查看时间线</button>
        <RecordJson record={entry} keyword={list.keyword} />
        <dl>
          {!entry.rule_results?.length && <><dt>处理结果</dt><dd>{entry.reason || '待处理'}</dd></>}
          <dt>事件类型</dt><dd>{entry.type}</dd>
          <dt>追踪 ID</dt><dd>{entry.trace_id}</dd>
          <dt>事件标识</dt><dd>{entry.event_id}</dd>
          <dt>事件源实例</dt><dd>{entry.source_id}</dd>
          {entry.type === 'gitea.push' ? <>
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
        <EventActions entry={entry} refresh={list.generation} />
      </>} />
    {timeline && <TraceTimeline key={timeline} path={`admin/events/${encodeURIComponent(timeline)}/timeline`}
      onClose={() => setTimeline('')} />}
  </div>;
}
