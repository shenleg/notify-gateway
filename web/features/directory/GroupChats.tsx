// 维护群聊别名与原始 ID；保存与高级 YAML 共用配置。
import { MessagesSquare, Plus, Trash2 } from 'lucide-react';
import { PanelHeading } from '../../shared/ui/workspace';
import { useEffect, useState } from 'react';
import { api } from '../../shared/api/api';
import { Button, Empty, Loading } from '../../shared/ui/controls';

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
  return <section className="desk-panel group-directory">
    <PanelHeading title="群聊映射" icon={MessagesSquare} />
    {!entries && !error && <Loading>正在读取群聊通讯录…</Loading>}
    {entries && <form onSubmit={async event => {
      event.preventDefault();
      setBusy(true);
      setError('');
      try { setEntries(await api<Entry[]>(path, 'PUT', entries)); setSaved(true); }
      catch (err) { setError((err as Error).message); }
      finally { setBusy(false); }
    }}>
      <fieldset className="group-entries" disabled={busy}>
        <legend className="sr-only">群聊映射</legend>
        {!entries.length && <Empty>暂无群聊映射，可添加群聊别名和原始群聊 ID。</Empty>}
        {entries.map((entry, i) => {
          const update = (change: Partial<Entry>) => edit(entries.map((value, j) => j === i ? { ...value, ...change } : value));
          return <div className="group-entry" key={i}>
            <label>群聊别名<input required maxLength={128} value={entry.alias} onChange={e => update({ alias: e.target.value })} /></label>
            <label>原始群聊 ID<input required maxLength={4096} value={entry.group_id} onChange={e => update({ group_id: e.target.value })} /></label>
            <button type="button" className="plain" onClick={() => edit(entries.filter((_, j) => i !== j))}><Trash2 aria-hidden="true" />移除映射</button>
          </div>;
        })}
        <div className="route-controls">
          <button type="button" className="plain" onClick={() => edit([...entries, { alias: '', group_id: '' }])}><Plus aria-hidden="true" />添加群聊</button>
          <Button type="submit" busy={busy}>保存通讯录</Button>
        </div>
      </fieldset>
    </form>}
    {saved && <p role="status">群聊通讯录已保存</p>}
    {error && <p role="alert">{error}</p>}
  </section>;
}
