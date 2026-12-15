// 查询投递任务并按投递标识打开关联事件的处理时间线。
import { useEffect, useState } from 'react';
import { api } from './api';
import { deliveryStatus, RecordFilters } from './RecordFilters';
import { TraceTimeline, type DeliveryRecord } from './TraceTimeline';

/** 展示投递列表和处理时间线；无需参数，查询失败就地提示。 */
export function DeliveryRecords() {
  const [records, setRecords] = useState<DeliveryRecord[]>([]);
  const [criteria, setCriteria] = useState({ query: '' });
  const [selected, setSelected] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(true);
  useEffect(() => {
    let active = true;
    api<DeliveryRecord[]>('admin/deliveries?' + criteria.query)
      .then(rows => { if (active) setRecords(rows); })
      .catch(err => { if (active) setError(err.message); })
      .finally(() => { if (active) setBusy(false); });
    return () => { active = false; };
  }, [criteria]);
  function apply(query: string) {
    setBusy(true);
    setError('');
    setSelected('');
    setCriteria({ query });
  }
  return <>
    <section className="events">
      <RecordFilters onApply={apply} />
      <div className="source-heading"><h2>投递任务</h2>
        <button className="plain" onClick={() => apply(criteria.query)} disabled={busy}>刷新投递</button></div>
      {error && <p role="alert">{error}</p>}
      {!error && !busy && !records.length && <p>暂无投递任务</p>}
      {!busy && !error && records.map(task => <article key={task.delivery_id}>
        <div className="source-heading"><h3>{task.channel_id}</h3>
          <span>{deliveryStatus[task.status] ?? task.status}</span></div>
        <div className="record-address">{task.address}</div>
        <code>{task.delivery_id}</code>
        <div><button className="plain" onClick={() => setSelected(task.delivery_id)}>查看时间线</button></div>
        {selected === task.delivery_id && <TraceTimeline path={`admin/deliveries/${encodeURIComponent(selected)}/timeline`}
          onClose={() => setSelected('')} />}
      </article>)}
    </section>
  </>;
}
