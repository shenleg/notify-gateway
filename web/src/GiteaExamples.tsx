// 选择并绑定默认关闭的 Gitea PR / Issue 路由示例。
import { useEffect, useState } from 'react';
import { api } from './api';

type Instance = { id: string; name: string; type: string; enabled: boolean };
type Binding = { enabled: boolean; source_id: string; repository: string; channel_id: string };
type Example = { type: string; name: string; rule: Binding };
const path = 'admin/rules/gitea';

/** 返回生命周期示例表单；sources 和 channels 是可绑定实例，加载及保存失败就地显示。 */
export function GiteaExamples({ sources, channels }: { sources: Instance[]; channels: Instance[] }) {
  const [examples, setExamples] = useState<Example[]>([]);
  const [selected, select] = useState('');
  const [binding, setBinding] = useState<Binding>();
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => {
    api<Example[]>(path).then(setExamples).catch(err => setError(err.message));
  }, []);

  return <section className="rules">
    <h2>Gitea 生命周期</h2>
    <form onChange={() => { setSaved(false); setError(''); }} onSubmit={async event => {
      event.preventDefault();
      if (!binding) return;
      setBusy(true);
      try {
        const rule = await api<Binding>(`${path}/${encodeURIComponent(selected)}`, 'PUT', binding);
        setExamples(items => items.map(item => item.type === selected ? { ...item, rule } : item));
        setBinding(rule);
        setSaved(true);
      } catch (err) { setError((err as Error).message); }
      finally { setBusy(false); }
    }}>
      <label>PR 与 Issue 示例<select value={selected} disabled={busy} onChange={event => {
        const kind = event.target.value;
        select(kind);
        setBinding(examples.find(item => item.type === kind)?.rule);
      }}>
        <option value="">请选择示例</option>
        {examples.map(item => <option key={item.type} value={item.type}>{item.name}</option>)}
      </select></label>
      {binding && <>
        <label>来源实例<select required={binding.enabled} value={binding.source_id} disabled={busy}
          onChange={e => setBinding({ ...binding, source_id: e.target.value })}>
          <option value="">请选择 Gitea 事件源</option>
          {sources.filter(s => s.type === 'gitea').map(s => <option key={s.id} value={s.id}>{s.name}{!s.enabled && '（已停用）'}</option>)}
        </select></label>
        <label>绑定仓库<input required={binding.enabled} value={binding.repository} disabled={busy} placeholder="组织名/仓库名"
          onChange={e => setBinding({ ...binding, repository: e.target.value })} /></label>
        <label>通知渠道<select required={binding.enabled} value={binding.channel_id} disabled={busy}
          onChange={e => setBinding({ ...binding, channel_id: e.target.value })}>
          <option value="">请选择 Webhook 实例</option>
          {channels.filter(c => c.type === 'webhook').map(c => <option key={c.id} value={c.id}>{c.name}{!c.enabled && '（已停用）'}</option>)}
        </select></label>
        <label className="rule-enable"><input type="checkbox" checked={binding.enabled} disabled={busy}
          onChange={e => setBinding({ ...binding, enabled: e.target.checked })} />启用示例</label>
        <button disabled={busy}>保存示例</button>
      </>}
    </form>
    {saved && <p role="status" className="success">示例已保存</p>}
    {error && <p role="alert">{error}</p>}
  </section>;
}
