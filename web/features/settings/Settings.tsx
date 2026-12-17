// 管理网关名称、通知控制、重试策略和相关审计。
import { History, RotateCw, Settings2 } from 'lucide-react';
import { PanelHeading } from '../../shared/ui/workspace';
import { useEffect, useState } from 'react';
import { api } from '../../shared/api/api';
import { NotificationControls } from './NotificationControls';
import { AuditTable } from '../logs/Logs';
import { Button, Loading } from '../../shared/ui/controls';

const retryPolicyPath = 'admin/retry-policy';
type RetryPolicy = { intervals_seconds: number[] };

function RetrySettings({ onSave }: { onSave: () => void }) {
  const [saved, setSaved] = useState<string>();
  const [intervals, setIntervals] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  function apply(policy: RetryPolicy) {
    const value = policy.intervals_seconds.join(', ');
    setSaved(value);
    setIntervals(value);
  }

  useEffect(() => {
    api<RetryPolicy>(retryPolicyPath).then(apply).catch(err => setError(err.message));
  }, []);

  return <section className="desk-panel">
    <PanelHeading title="重试策略" icon={RotateCw} />
    {!error && saved === undefined && <Loading>正在读取重试策略…</Loading>}
    <form onSubmit={async event => {
      event.preventDefault();
      const parts = intervals.trim() ? intervals.split(/[,，]/).map(value => value.trim()) : [];
      const seconds = parts.map(Number);
      // 与 YAML 和管理接口使用相同的上限，避免无效输入落成空策略或长期积压。
      if (parts.length > 32 || parts.some((value, index) =>
        !/^\d+$/.test(value) || seconds[index] < 1 || seconds[index] > 86400)) {
        setError('最多填写 32 个间隔，每个为 1–86400 秒的整数，用逗号分隔。');
        return;
      }
      setError('');
      setBusy(true);
      try {
        apply(await api<RetryPolicy>(retryPolicyPath, 'PUT', { intervals_seconds: seconds }));
        onSave();
      } catch (err) { setError((err as Error).message); }
      finally { setBusy(false); }
    }}>
      <label>重试间隔（秒）<input value={intervals} disabled={busy || saved === undefined}
        aria-describedby="retry-intervals-hint" onChange={event => setIntervals(event.target.value)} /></label>
      <Button busy={busy} disabled={saved === undefined || intervals === saved}>保存重试策略</Button>
    </form>
    <small id="retry-intervals-hint">按重试顺序用逗号分隔，留空停用后续调度。已安排的重试时间不变。</small>
    {error && <div role="alert">{error}</div>}
  </section>;
}

/** 呈现网关设置；保存后用 onSave 同步名称，请求失败就地提示。 */
export function Settings({ saved, onSave }: { saved: string; onSave: (name: string) => void }) {
  const [name, setName] = useState(saved);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [auditRevision, setAuditRevision] = useState(0);
  return <div className="panel-stack settings-workspace">
    <section className="desk-panel">
      <PanelHeading title="基本设置" icon={Settings2} />
      <form onSubmit={async event => {
        event.preventDefault();
        setBusy(true);
        setError('');
        try {
          const result = await api<{ gateway_name: string }>('admin/settings', 'PUT', { gateway_name: name.trim() });
          onSave(result.gateway_name);
          setName(result.gateway_name);
        } catch (err) { setError((err as Error).message); }
        finally { setBusy(false); }
      }}>
        <label>网关名称<input required maxLength={64} value={name} disabled={busy}
          onChange={event => setName(event.target.value)} /></label>
        <Button busy={busy} disabled={!name.trim() || name.trim() === saved}>保存名称</Button>
      </form>
      {error && <p role="alert">{error}</p>}
    </section>
    <NotificationControls onSave={() => setAuditRevision(current => current + 1)} />
    <RetrySettings onSave={() => setAuditRevision(current => current + 1)} />
    <section className="desk-panel">
      <PanelHeading title="操作记录" icon={History} />
      <AuditTable key={`${saved}:${auditRevision}`} />
    </section>
  </div>;
}
