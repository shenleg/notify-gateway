// 日志查询使用的脱敏字段与历史留存设置表单。
import { useEffect, useState } from 'react';
import { api } from '../../shared/api/api';
import { Button, Loading } from '../../shared/ui/controls';

type LogSettings = { sensitive_fields: string[] };

/** 读取并保存额外的脱敏字段；保存成功后调用 onSaved，错误就地显示。 */
export function SensitiveFields({ onSaved }: { onSaved: () => void }) {
  const [saved, setSaved] = useState<string>();
  const [fields, setFields] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [updated, setUpdated] = useState(false);
  function apply(settings: LogSettings) {
    const text = settings.sensitive_fields.join(', ');
    setSaved(text);
    setFields(text);
  }
  useEffect(() => {
    api<LogSettings>('admin/logs/settings').then(apply).catch(err => setError(err.message));
  }, []);
  return <section>
    <form onSubmit={async event => {
      event.preventDefault();
      setBusy(true);
      setError('');
      try {
        const sensitive_fields = fields.split(/[,，]/).map(name => name.trim()).filter(Boolean);
        apply(await api<LogSettings>('admin/logs/settings', 'PUT', { sensitive_fields }));
        setUpdated(true);
        onSaved();
      } catch (err) { setError((err as Error).message); }
      finally { setBusy(false); }
    }}>
      <label>额外敏感字段<input value={fields} disabled={busy || saved === undefined}
        placeholder="多个字段名用逗号分隔" onChange={event => {
          setFields(event.target.value);
          setUpdated(false);
        }} /></label>
      <Button busy={busy} disabled={saved === undefined || saved === fields}>保存字段</Button>
    </form>
    {error && <div role="alert">{error}</div>}
    {!error && saved === undefined && <Loading>正在读取脱敏字段…</Loading>}
    {updated && <div role="status" className="success">脱敏字段已保存</div>}
  </section>;
}

/** 读取并保存历史留存天数；保存成功后调用 onSaved，错误就地显示。 */
export function RetentionSettings({ onSaved }: { onSaved: () => void }) {
  const [saved, setSaved] = useState<number>();
  const [days, setDays] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [updated, setUpdated] = useState(false);
  type Settings = { retention_days: number };
  function apply(settings: Settings) {
    setSaved(settings.retention_days);
    setDays(String(settings.retention_days));
  }
  useEffect(() => {
    api<Settings>('admin/logs/retention').then(apply).catch(err => setError(err.message));
  }, []);
  return <section>
    <form onSubmit={async event => {
      event.preventDefault();
      setBusy(true);
      setError('');
      try {
        apply(await api<Settings>('admin/logs/retention', 'PUT', { retention_days: Number(days) }));
        setUpdated(true);
        onSaved();
      } catch (err) { setError((err as Error).message); }
      finally { setBusy(false); }
    }}>
      <label>历史留存天数<input type="number" min="1" step="1" required value={days}
        disabled={busy || saved === undefined} onChange={event => {
          setDays(event.target.value);
          setUpdated(false);
        }} /></label>
      <Button busy={busy} disabled={saved === undefined || saved === Number(days)}>保存留存设置</Button>
    </form>
    <p>到期历史将自动清理，未完成任务及其关联记录不受影响。</p>
    {error && <div role="alert">{error}</div>}
    {!error && saved === undefined && <Loading>正在读取留存设置…</Loading>}
    {updated && <div role="status" className="success">留存设置已保存</div>}
  </section>;
}
