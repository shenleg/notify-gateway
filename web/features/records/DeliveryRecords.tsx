// 显示原投递任务和尝试，提供单条、选中批次及事件补发。
import { useState } from 'react';
import { api } from '../../shared/api/api';
import { deliveryStatus as outcomes, Highlight, RecordControls, RecordFilters, RecordJson, useRecordList } from './RecordFilters';
import { TraceTimeline } from './TraceTimeline';
import { Badge, Button, ListFeedback } from '../../shared/ui/controls';
import { ConfirmDialog } from '../../shared/ui/overlays';
import { statusTone } from './statusTone';

type Delivery = {
  trace_id: string; notification_id: string; delivery_id: string; channel_id: string; address: string;
  target_kind: string | null; target_id: string | null;
  message: string; subject: string | null; status: string; created_at: string; next_retry_at: string | null;
  resend_blocked_reason: string | null; control_mode: string; cancellation_reason: string | null; recovery_status: string | null;
  attempts: { id: number; started_at: string; finished_at: string | null; status: string;
    detail: string | null; http_status: number | null; nwt_result?: {
      submission: string; request_id: string | null; recipients: { skipped: boolean; submitted: boolean;
        transport_acknowledged: boolean; has_error: boolean }[];
    } }[];
};
type Scope = { delivery_ids: string[] } | { trace_id: string };
type Result = { queued: string[]; skipped: { delivery_id: string; reason: string }[] };
const unavailable: Record<string, string> = {
  nwt_receipt_check: '请先核对收件侧', transport_acknowledged: '已有传输确认',
  success: '已成功', cancelled: '已取消', pending: '待发送', sending: '发送中',
  retry_scheduled: '等待自动重试', missing: '任务不存在', recovery_hold: '恢复后待核对',
  notification_closed: '通知已关闭', recovery_confirmed: '已完成恢复确认的一次尝试',
};

/** 显示全部最近任务或 traceId 对应的事件任务；revision 变化时刷新，失败时就地提示。 */
export function DeliveryRecords({ traceId, revision }: { traceId?: string; revision?: string }) {
  const [timeline, setTimeline] = useState('');
  const list = useRecordList<Delivery>('admin/deliveries', { paged: !traceId,
    fixedQuery: traceId ? new URLSearchParams({ trace_id: traceId }).toString() : '', revision });
  const { rows: tasks, error: loadError, refresh } = list;
  const [selected, setSelected] = useState<string[]>([]);
  const [result, setResult] = useState<Result>();
  const [error, setError] = useState('');
  const [recovery, setRecovery] = useState<Delivery>();
  const [busy, setBusy] = useState(false);
  const eligible = tasks?.filter(task => task.resend_blocked_reason === null) ?? [];
  const chosen = eligible.filter(task => selected.includes(task.delivery_id)).map(task => task.delivery_id);

  async function resend(scope: Scope) {
    setBusy(true);
    setResult(undefined);
    setError('');
    try {
      const queued = await api<Result>('admin/deliveries/resend', 'POST', scope);
      setResult(queued);
      setSelected([]);
      // 排队已成功时，即使刷新读取失败，也不能让旧状态继续提供补发按钮。
      refresh();
    } catch (err) { setError((err as Error).message); }
    finally { setBusy(false); }
  }

  async function retryRecovery(task: Delivery) {
    setRecovery(undefined);
    setBusy(true);
    setError('');
    try {
      await api(`admin/deliveries/${encodeURIComponent(task.delivery_id)}/recovery-retry`, 'POST', { confirm: true });
      refresh();
    } catch (err) { setError((err as Error).message); }
    finally { setBusy(false); }
  }

  function applyFilters(query: string) {
    setSelected([]);
    setResult(undefined);
    setError('');
    setTimeline('');
    list.apply(query);
  }

  return <div className="delivery-records">
    {!traceId && <>
      <RecordFilters onApply={applyFilters} />
      <RecordControls list={{ ...list, setPage: page => { setSelected([]); list.setPage(page); } }} />
    </>}
    <div className="resend-actions">
      {!traceId && <Button variant="secondary" busy={list.loading} disabled={busy} onClick={() => {
        setError(''); refresh();
      }}>刷新投递记录</Button>}
      {tasks && (traceId
        ? <Button busy={busy} disabled={!!loadError || !eligible.length} onClick={() => void resend({ trace_id: traceId })}>补发此事件失败项</Button>
        : <Button busy={busy} disabled={!!loadError || !chosen.length} onClick={() => void resend({ delivery_ids: chosen })}>补发选中项</Button>)}
      {!!tasks?.length && <span>可补发 {eligible.length} 项{!traceId && ` · 已选 ${chosen.length} 项`}</span>}
    </div>
    {result && <p role="status">已安排 {result.queued.length} 项补发，跳过 {result.skipped.length} 项。
      {result.skipped.length > 0 && ` ${[...new Set(result.skipped.map(item => unavailable[item.reason] || '状态已变更'))].join('、')}。`}
    </p>}
    {(error || loadError) && <p role="alert">{error || loadError}</p>}
    <ListFeedback rows={tasks} error={loadError} loading="正在加载投递记录…"
      empty={traceId ? '此事件未产生投递任务，无法补发。' : '暂无投递任务。'} />
    <ConfirmDialog open={!!recovery} title="再次尝试投递？" confirm="确认再次尝试"
      onClose={() => setRecovery(undefined)} onConfirm={() => { if (recovery) void retryRecovery(recovery); }}>
      投递标识：<code>{recovery?.delivery_id}</code>。原机可能已发送，请先核对接收端记录。
    </ConfirmDialog>
    {tasks?.map(task => <div key={task.delivery_id} className="delivery">
      <h3 className="delivery-heading">投递任务{' · '}<Badge tone={statusTone(task.status === 'pending' && task.control_mode === 'paused' ? 'paused' : task.status)}>
        {task.status === 'pending' && task.control_mode === 'paused' ? '已暂停' : (outcomes[task.status] || task.status)}
      </Badge></h3>
      {task.cancellation_reason && <p>{task.cancellation_reason}</p>}
      {task.control_mode === 'paused' && task.next_retry_at && <p>重试已暂停</p>}
      {task.recovery_status && <p>备份时：{outcomes[task.recovery_status] || task.recovery_status}。</p>}
      {task.status === 'recovery_hold' && <>
        <p>原机可能已发送，不会自动重发。请按投递标识核对接收端记录。</p>
        <button className="plain" disabled={busy || !!loadError || task.control_mode === 'closed' || task.resend_blocked_reason === 'nwt_receipt_check'} onClick={() => setRecovery(task)}>再次尝试此任务</button>
      </>}
      <div className="resend-actions">
        {!traceId && <label className="resend-choice">
          <input type="checkbox" aria-label={`选择投递任务 ${task.delivery_id}`}
            disabled={busy || !!loadError || task.resend_blocked_reason !== null} checked={chosen.includes(task.delivery_id)}
            onChange={event => setSelected(event.target.checked ? [...chosen, task.delivery_id]
              : chosen.filter(id => id !== task.delivery_id))} />选择任务
        </label>}
        {task.resend_blocked_reason === null
          ? <button className="plain" disabled={busy || !!loadError} onClick={() => void resend({ delivery_ids: [task.delivery_id] })}>补发此任务</button>
          : <small>{unavailable[task.resend_blocked_reason] || '当前状态'}，不可补发</small>}
      </div>
      {!traceId && <>
        <button className="plain" onClick={() => setTimeline(task.delivery_id)}>查看时间线</button>
        {timeline === task.delivery_id && <TraceTimeline path={`admin/deliveries/${encodeURIComponent(timeline)}/timeline`}
          onClose={() => setTimeline('')} />}
      </>}
      <dl>
        {!traceId && <><dt>追踪 ID</dt><dd>{task.trace_id}</dd></>}
        <dt>通知标识</dt><dd>{task.notification_id}</dd>
        <dt>投递标识</dt><dd>{task.delivery_id}</dd>
        <dt>渠道实例</dt><dd>{task.channel_id}</dd>
        <dt>{task.target_kind ? '服务地址' : '接收地址'}</dt><dd>{task.address}</dd>
        {task.target_kind && <><dt>{task.target_kind === 'group' ? '原始群聊 ID' : '原始用户 ID'}</dt><dd>{task.target_id}</dd></>}
        {task.subject && <><dt>消息主题</dt><dd>{task.subject}</dd></>}
        <dt>消息正文</dt><dd className="delivery-message"><Highlight text={task.message} keyword={list.keyword} /></dd>
        <dt>创建时间</dt><dd>{new Date(task.created_at).toLocaleString('zh-CN')}</dd>
        {task.next_retry_at && <>
          <dt>下次重试</dt><dd><time dateTime={task.next_retry_at}>{new Date(task.next_retry_at).toLocaleString('zh-CN')}</time></dd>
        </>}
      </dl>
      <RecordJson record={task} keyword={list.keyword} />
      {Array.isArray(task.attempts) && task.attempts.map((attempt, index) => <div key={attempt.id}><p>
        第 {index + 1} 次尝试 · {new Date(attempt.started_at).toLocaleString('zh-CN')}
        {attempt.finished_at && ` 至 ${new Date(attempt.finished_at).toLocaleString('zh-CN')}`}
        {' · '}{outcomes[attempt.status]}
        {attempt.detail && attempt.detail !== outcomes[attempt.status] && ` · ${attempt.detail}`}
        {attempt.http_status && ` · HTTP ${attempt.http_status}`}
      </p>{attempt.nwt_result && <details>
        <summary>内网通提交详情</summary>
        <p>提交：{({ none: '未提交', some: '部分提交', all: '全部提交', unknown: '未知' } as Record<string, string>)[attempt.nwt_result.submission]}；实际送达未验证</p>
        {attempt.nwt_result.request_id && <p>上游请求 ID：{attempt.nwt_result.request_id}</p>}
        {Array.isArray(attempt.nwt_result.recipients) && attempt.nwt_result.recipients.length > 0 && <ol>{attempt.nwt_result.recipients.map((member, i) =>
          <li key={i}>{member.skipped ? '已跳过' : member.submitted ? '已提交' : '未提交'}；
            {member.transport_acknowledged ? '传输已确认' : '传输未确认'}{member.has_error && '；有错误'}</li>)}</ol>}
      </details>}</div>)}
    </div>)}
  </div>;
}
