// 两个记录页面使用同一处理时间线；报告内容只以文本呈现。
import { useEffect, useState } from 'react';
import { api } from '../../shared/api/api';
import { deliveryStatus, eventOutcome } from './RecordFilters';
import { Drawer } from '../../shared/ui/overlays';
import { Empty, Loading } from '../../shared/ui/controls';

export type DeliveryRecord = {
  delivery_id: string; notification_id: string; channel_id: string; trace_id: string;
  address: string; target_kind?: string | null; target_id?: string | null; message: string; subject?: string | null; status: string; next_retry_at: string | null;
};
type Step = {
  kind: string; time: string | null; rule_id?: string; outcome?: string; reason?: string; count?: number;
  delivery_id?: string; number?: number; status?: string | number; http_status?: number;
  detail?: string; finished_at?: string; path?: string; method?: string; message?: string;
};
type Timeline = {
  event: { trace_id: string }; raw: unknown; parsed: unknown; steps: Step[];
  deliveries: DeliveryRecord[];
};

function displayTime(value: string) {
  const date = new Date(value);
  return Number.isNaN(date.valueOf()) ? value : date.toLocaleString('zh-CN');
}

function describe(step: Step) {
  switch (step.kind) {
    case 'received': return '接收事件';
    case 'rule': return `${eventOutcome[step.outcome ?? ''] ?? step.outcome}${step.reason ? ` · ${step.reason}` : ''}`;
    case 'rule_result': return [step.rule_id, step.status === 'stopped' ? '匹配后停止' : eventOutcome[String(step.status)] ?? step.status, step.reason].filter(Boolean).join(' · ');
    case 'duplicate': return `重复上报 ${step.count} 次（最近一次）`;
    case 'delivery': return '创建投递任务';
    case 'attempt': return [`第 ${step.number} 次尝试`, deliveryStatus[String(step.status)] ?? step.status,
      step.http_status && `HTTP ${step.http_status}`, step.detail,
      step.finished_at && `结束于 ${displayTime(step.finished_at)}`].filter(Boolean).join(' · ');
    case 'access': return `关联访问日志 · ${step.method} ${step.path} · HTTP ${step.status}`;
    case 'system': return `关联系统日志 · ${step.message}`;
    default: return step.kind;
  }
}

/** 从 path 加载处理时间线；onClose 关闭面板，读取失败在面板就地提示。 */
export function TraceTimeline({ path, onClose }: { path: string; onClose: () => void }) {
  const [result, setResult] = useState<Timeline>();
  const [error, setError] = useState('');
  useEffect(() => {
    let active = true;
    api<Timeline>(path).then(value => { if (active) setResult(value); })
      .catch(err => { if (active) setError(err.message); });
    return () => { active = false; };
  }, [path]);
  return <Drawer open title="处理时间线" onClose={onClose} closeLabel="关闭时间线">
    <section className="trace-timeline" aria-label="处理时间线">
      {error ? <p role="alert">{error}</p> : !result ? <Loading>正在加载时间线…</Loading> : <>
        <p>追踪 ID <code>{result.event.trace_id}</code></p>
        <ol>{result.steps.map((step, index) => <li key={index}>
          <time dateTime={step.time ?? undefined}>{step.time ? displayTime(step.time) : '时间未记录'}</time>
          <div>{describe(step)}</div>{step.delivery_id && <code>{step.delivery_id}</code>}
        </li>)}</ol>
        {!result.deliveries.length && <Empty>未生成投递任务</Empty>}
        {result.deliveries.map(task => <details key={task.delivery_id} className="delivery">
          <summary>渲染内容 · {task.channel_id} · {deliveryStatus[task.status] ?? task.status}</summary>
          <dl><dt>投递标识</dt><dd>{task.delivery_id}</dd><dt>{task.target_kind ? '服务地址' : '接收地址'}</dt><dd>{task.address}</dd>
            {task.target_kind && <><dt>{task.target_kind === 'group' ? '原始群聊 ID' : '原始用户 ID'}</dt><dd>{task.target_id}</dd></>}
            {task.next_retry_at && <><dt>下次重试</dt><dd>{displayTime(task.next_retry_at)}</dd></>}
            {task.subject && <><dt>消息主题</dt><dd>{task.subject}</dd></>}
            <dt>消息正文</dt><dd className="delivery-message">{task.message}</dd></dl>
        </details>)}
        <details><summary>原始报文（脱敏）</summary>
          {result.raw == null ? <p>未记录可脱敏的原始报文</p> : <pre>{JSON.stringify(result.raw, null, 2)}</pre>}
        </details>
        <details><summary>解析数据（脱敏）</summary><pre>{JSON.stringify(result.parsed, null, 2)}</pre></details>
      </>}
    </section>
  </Drawer>;
}
