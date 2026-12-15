// 维护群聊别名与原始 ID；保存与高级 YAML 共用配置。
import { useEffect, useState } from 'react';
import { api } from './api';

type Entry = { alias: string; group_id: string };
const path = 'admin/group-chats';

/** 加载并保存群聊通讯录；请求失败时保留草稿并显示错误。 */
export function GroupChats() {
  const [entries, setEntries] = useState<Entry[]>();
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => { api<Entry[]>(path).then(setEntries).catch(err => setError(err.message)); }, []);
  function edit(next: Entry[]) {
    setEntries(next);
    setSaved(false);
    setError('');
  }
  return <section className="rules">
    <h2>群聊通讯录</h2>
    {entries && <form onSubmit={async event => {
      event.preventDefault();
      setBusy(true);
      setError('');
      try { setEntries(await api<Entry[]>(path, 'PUT', entries)); setSaved(true); }
      catch (err) { setError((err as Error).message); }
      finally { setBusy(false); }
    }}>
      <fieldset disabled={busy}>
        <legend>群聊映射</legend>
        {entries.map((entry, i) => {
          const update = (change: Partial<Entry>) => edit(entries.map((value, j) => j === i ? { ...value, ...change } : value));
          return <div className="route-fields" key={i}>
            <label>群聊别名<input required maxLength={128} value={entry.alias} onChange={e => update({ alias: e.target.value })} /></label>
            <label>原始群聊 ID<input required maxLength={4096} value={entry.group_id} onChange={e => update({ group_id: e.target.value })} /></label>
            <button type="button" className="plain" onClick={() => edit(entries.filter((_, j) => i !== j))}>移除映射</button>
          </div>;
        })}
        <div className="route-controls">
          <button type="button" className="plain" onClick={() => edit([...entries, { alias: '', group_id: '' }])}>添加群聊</button>
          <button type="submit">保存通讯录</button>
        </div>
      </fieldset>
    </form>}
    {saved && <p role="status">群聊通讯录已保存</p>}
    {error && <p role="alert">{error}</p>}
  </section>;
}
