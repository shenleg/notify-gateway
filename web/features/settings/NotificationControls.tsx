// 管理各范围的运行状态，并在关闭前确认实际待取消任务数。
import { SlidersHorizontal } from 'lucide-react';
import { PanelHeading } from '../../shared/ui/workspace';
import { useEffect, useRef, useState } from 'react';
import { api } from '../../shared/api/api';
import { Badge, Button, Loading } from '../../shared/ui/controls';
import { ConfirmDialog } from '../../shared/ui/overlays';

const path = 'admin/notification-controls';
const labels = { global: '全局', source: '事件源', event_type: '事件类型', channel: '渠道', rule: '规则' };
const modes = { open: '已开启', paused: '已暂停', closed: '已关闭' };
type Scope = keyof typeof labels;
type Mode = keyof typeof modes;
type Control = { scope: Scope; key: string; mode: Mode };
type Preview = { cancel_count: number; confirmation: string };
type Option = { id: string; name?: string };

/** 显示运行控制表单；变更成功后调用 onSave 刷新操作记录，失败时显示原因。 */
export function NotificationControls({ onSave }: { onSave: () => void }) {
  const [scope, setScope] = useState<Scope>('global');
  const [key, setKey] = useState('');
  const [controls, setControls] = useState<Control[]>();
  const [choices, setChoices] = useState<Partial<Record<Scope, Option[]>>>({});
  const [preview, setPreview] = useState<Preview>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const closeTrigger = useRef<HTMLButtonElement>(null);
  const target = { scope, key: scope === 'global' ? '' : key.trim() };
  const current = controls?.find(item => item.scope === target.scope && item.key === target.key)?.mode ?? 'open';
  const disabled = busy || !controls || (scope !== 'global' && !target.key);

  useEffect(() => {
    api<Control[]>(path).then(setControls).catch(err => setError(err.message));
    Promise.all([
      api<Option[]>('admin/sources'), api<Option[]>('admin/channels'),
      api<(Option & { event_type: string })[]>('admin/rules'),
    ]).then(([source, channel, rule]) => setChoices({ source, channel, rule,
      event_type: [...new Set(rule.map(item => item.event_type))].map(id => ({ id })),
    })).catch(err => setError(err.message));
  }, []);

  async function apply(mode: Mode) {
    setError('');
    setNotice('');
    setBusy(true);
    try {
      const result = await api<Control & { cancelled: number }>(path, 'PUT', {
        ...target, mode, ...(mode === 'closed' ? { confirmation: preview?.confirmation } : {}),
      });
      setControls(await api<Control[]>(path));
      setNotice(mode === 'closed' ? `已关闭通知，取消 ${result.cancelled} 个任务。` : modes[mode]);
      onSave();
    } catch (err) { setError((err as Error).message); }
    finally { setBusy(false); setPreview(undefined); }
  }

  return <section className="desk-panel" aria-labelledby="notification-controls-heading">
    <PanelHeading title="通知控制" id="notification-controls-heading" icon={SlidersHorizontal} />
    <div className="control-fields">
      <label>范围<select value={scope} disabled={busy} onChange={event => {
        setScope(event.target.value as Scope); setKey(''); setPreview(undefined); setNotice(''); setError('');
      }}>
        {Object.entries(labels).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
      </select></label>
      {scope !== 'global' && <label>{labels[scope]}标识<input value={key} disabled={busy} maxLength={256}
        list="notification-control-options" onChange={event => { setKey(event.target.value); setPreview(undefined); setNotice(''); setError(''); }} />
        <datalist id="notification-control-options">{choices[scope]?.map(({ id, name }) =>
          <option key={id} value={id} label={name} />)}</datalist>
      </label>}
    </div>
    {!controls && !error && <Loading>正在读取通知控制…</Loading>}
    {controls && <p>当前范围：<Badge tone={current === 'open' ? 'success' : current === 'paused' ? 'warning' : 'neutral'}>{modes[current]}</Badge></p>}
    {busy && !preview && !notice && <Loading>正在处理通知控制…</Loading>}
    <div className="control-actions">
      <Button variant="secondary" disabled={disabled || current === 'paused' || !!preview} onClick={() => void apply('paused')}>暂停投递</Button>
      <button disabled={disabled || current === 'open' || !!preview} onClick={() => void apply('open')}>
        {current === 'closed' ? '重新开启' : '恢复投递'}
      </button>
      <Button ref={closeTrigger} variant="danger" disabled={disabled || current === 'closed' || !!preview} onClick={async () => {
        setBusy(true); setError(''); setNotice('');
        try { setPreview(await api<Preview>(path + '/preview', 'POST', target)); }
        catch (err) { setError((err as Error).message); }
        finally { setBusy(false); }
      }}>关闭通知</Button>
    </div>
    <ConfirmDialog open={!!preview} title="确认关闭通知" confirm="确认关闭" cancel="返回" busy={busy} returnFocus={closeTrigger}
      onClose={() => setPreview(undefined)} onConfirm={() => void apply('closed')}>
      将取消 {preview?.cancel_count} 个待发送任务。已发出的请求无法撤回，重新开启不会追发。
    </ConfirmDialog>
    {notice && <p role="status">{notice}</p>}
    {error && <p role="alert">{error}</p>}
    {!!controls?.length && <ul aria-label="生效中的控制">
      {controls.map(item => <li key={`${item.scope}:${item.key}`}>
        <button className="plain" disabled={busy} onClick={() => {
          setScope(item.scope); setKey(item.key); setPreview(undefined); setNotice(''); setError('');
        }}>{labels[item.scope]}{item.key && ` · ${item.key}`} · {modes[item.mode]}</button>
      </li>)}
    </ul>}
  </section>;
}
