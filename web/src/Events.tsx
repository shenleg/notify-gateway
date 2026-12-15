// 从事件处理记录按追踪 ID 展开通知、投递任务和实际尝试。
import { useEffect, useState } from 'react';
import { api } from './api';
import { DeliveryRecords } from './DeliveryRecords';
import { eventOutcome, RecordFilters } from './RecordFilters';
import { TraceTimeline } from './TraceTimeline';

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

/** 返回事件列表及业务详情，无需参数；管理接口不可用时保留已加载记录并提示。 */
export function Events() {
  const [entries, setEntries] = useState<RecordEntry[]>([]);
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const [names, setNames] = useState<Record<string, string>>({});
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [criteria, setCriteria] = useState({ query: '' });
  const [selected, setSelected] = useState('');
  async function refresh(query = criteria.query) {
    setError('');
    setBusy(true);
    try {
      const sources = await api<{ id: string; name: string }[]>('admin/sources');
      setNames(Object.fromEntries(sources.map(source => [source.id, source.name])));
      setEntries(await api<RecordEntry[]>('admin/events?' + query));
    } catch (err) { setError((err as Error).message); }
    finally { setBusy(false); }
  }
  useEffect(() => { void refresh(criteria.query); }, [criteria]);
  return <section className="events">
    <RecordFilters onApply={query => { setSelected(''); setCriteria({ query }); }} />
    <div className="source-heading">
      <h2>最近接收</h2>
      <button className="plain" onClick={() => void refresh()} disabled={busy}>刷新事件</button>
    </div>
    {error && <p role="alert">{error}</p>}
    {!error && !busy && !entries.length && <p>暂无事件</p>}
    {entries.map(entry => <article key={entry.trace_id}>
      <div className="source-heading">
        <h3>{entry.repository || entry.type}</h3>
        <span>{eventOutcome[entry.outcome ?? entry.status] ?? entry.status}</span>
      </div>
      <div>{names[entry.source_id] || entry.source_id} · {entry.actor || '未知操作人'}{entry.type === 'gitea.push' && (entry.branch || entry.data.ref) && ` · ${entry.branch || entry.data.ref}`}</div>
      <p>接收于 {new Date(entry.received_at).toLocaleString('zh-CN')} · 重复上报 {entry.duplicates} 次</p>
      <button className="plain" onClick={() => setSelected(entry.trace_id)}>查看时间线</button>
      {selected === entry.trace_id && <TraceTimeline path={`admin/events/${encodeURIComponent(selected)}/timeline`}
        onClose={() => setSelected('')} />}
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
        {expanded[entry.trace_id] && <DeliveryRecords traceId={entry.trace_id} revision={entry} />}
      </details>
    </article>)}
  </section>;
}
