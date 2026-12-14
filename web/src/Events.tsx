// 从管理接口读取最近的事件处理记录，区分已接收、未匹配和重复上报。
import { useEffect, useState } from 'react';
import { api } from './api';

type RecordEntry = {
  source_id: string; event_id: string; trace_id: string; type: string;
  received_at: string; actor: string | null; repository?: string; branch?: string | null;
  status: string; reason: string | null; duplicates: number;
  data: { ref?: string; before?: string; after?: string; head_commit?: { timestamp?: string } };
};

/** 返回事件列表及业务详情，无需参数；管理接口不可用时保留已加载记录并提示。 */
export function Events() {
  const [entries, setEntries] = useState<RecordEntry[]>([]);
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
        <span>{entry.status === 'unmatched' ? '未匹配' : '待处理'}</span>
      </div>
      <div>{names[entry.source_id] || entry.source_id} · {entry.actor || '未知操作人'}{entry.repository && ` · ${entry.branch || entry.data.ref}`}</div>
      <p>接收于 {new Date(entry.received_at).toLocaleString('zh-CN')} · 重复上报 {entry.duplicates} 次</p>
      <details>
        <summary>查看详情</summary>
        <dl>
          <dt>处理结果</dt><dd>{entry.reason || '待处理'}</dd>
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
      </details>
    </article>)}
  </section>;
}
