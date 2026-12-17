// 呈现北京日历日的事件与投递指标，并将处理器状态与渠道观测分开。
import { Network } from 'lucide-react';
import { PanelHeading } from '../../shared/ui/workspace';
import { useEffect, useState } from 'react';
import { api } from '../../shared/api/api';
import { Badge, Button, ListFeedback, Loading, type Tone } from '../../shared/ui/controls';
import { Icon } from '../../shared/ui/Icon';

type ChannelStatus = 'disabled' | 'unobserved' | 'ok' | 'unknown' | 'error';
type Summary = {
  time: string; events: number; success_rate: number | null;
  succeeded: number; completed: number; failed: number; backlog: number; held: number;
  processor: 'ok' | 'stopped';
  channels: { id: string; name: string; status: ChannelStatus; observed_at: string | null }[];
};

const channelLabels: Record<ChannelStatus, [Tone, string]> = {
  disabled: ['neutral', '已停用'], unobserved: ['neutral', '暂无投递'], ok: ['success', '投递正常'],
  unknown: ['warning', '结果未知'], error: ['danger', '投递异常'],
};
const timeFormat = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit',
});

/** 显示当前概览与最近投递结果；无需参数，加载失败在页面内提示，可刷新重试。 */
export function Overview() {
  const [snapshot, setSnapshot] = useState<Summary>();
  const [status, setStatus] = useState('');
  const [error, setError] = useState(false);
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    let active = true;
    api<Summary>('admin/overview').then(snapshot => {
      if (active) setSnapshot(snapshot);
    }).catch(() => { if (active) setError(true); });
    fetch('/health/ready', { cache: 'no-store' }).then(async response => {
      const health = await response.json();
      if (!active) return;
      setStatus(response.ok && health.ready ? (health.config === 'fallback' ? '就绪 · 配置已回退' : '就绪')
        : response.status === 503 ? '未就绪' : '无法确认就绪状态');
    }).catch(() => { if (active) setStatus('无法确认就绪状态'); });
    return () => { active = false; };
  }, [revision]);

  return <div className="overview panel-stack">
    <div className="overview-toolbar">
      <div role="status" className="overview-health">
        <Badge tone={status === '就绪' ? 'success' : status === '未就绪' ? 'danger' : status ? 'warning' : 'info'}>网关：{status || '检查中'}</Badge>
        {snapshot && <Badge tone={snapshot.processor === 'ok' ? 'success' : 'danger'}>
          {snapshot.processor === 'ok' ? '处理器运行中' : '处理器已停止'}</Badge>}
      </div>
      <Button type="button" variant="secondary" busy={!snapshot && !error} onClick={() => {
        setSnapshot(undefined);
        setStatus('');
        setError(false);
        setRevision(value => value + 1);
      }}>{(snapshot || error) && <Icon name="refresh" />}刷新概览</Button>
    </div>
    {error && <p role="alert">暂时无法读取概览，请检查网关状态后刷新。</p>}
    {!snapshot && !error && <Loading>正在读取概览…</Loading>}
    {snapshot && <>
      <div className="overview-reading">
      <p className="overview-period">北京时间 {snapshot.time.slice(0, 10)}</p>
      <dl className="overview-metrics">
        <div><dt>今日事件</dt><dd>{snapshot.events}</dd></div>
        <div><dt>今日投递成功率</dt><dd>{snapshot.success_rate === null ? '—' : `${snapshot.success_rate}%`}</dd>
          <dd className="overview-note">{snapshot.succeeded} 成功 / {snapshot.completed} 已结算任务</dd></div>
        <div><dt>今日投递失败</dt><dd>{snapshot.failed}</dd></div>
        <div><dt>积压任务</dt><dd>{snapshot.backlog}</dd><dd className="overview-note">含跨日与待重试</dd></div>
      </dl>
      </div>
      {snapshot.held > 0 && <p>恢复后待核对：{snapshot.held} 项，不会自动投递。</p>}
      <section className="desk-panel" aria-labelledby="overview-channels">
        <PanelHeading title="渠道状态" id="overview-channels" icon={Network} />
        {snapshot.channels.length > 0 && <div className="table-scroll" role="region" aria-label="渠道状态表" tabIndex={0}><table className="overview-channels">
          <thead><tr><th scope="col">渠道</th><th scope="col">状态</th><th scope="col">最近正式投递</th></tr></thead>
          <tbody>{snapshot.channels.map(channel => <tr key={channel.id}>
            <td>{channel.name}</td>
            <td><Badge tone={channelLabels[channel.status][0]}>{channelLabels[channel.status][1]}</Badge></td>
            <td>{channel.observed_at
              ? <time dateTime={channel.observed_at}>{timeFormat.format(new Date(channel.observed_at))}</time> : '—'}</td>
          </tr>)}</tbody>
        </table></div>}
        <ListFeedback rows={snapshot.channels} loading="正在读取渠道状态…" empty="尚未配置投递渠道。" />
      </section>
    </>}
  </div>;
}
