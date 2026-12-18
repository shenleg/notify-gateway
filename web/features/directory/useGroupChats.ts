// 管理群聊通讯录的已保存列表、单条编辑和提交状态。
import { useEffect, useState } from 'react';
import { loadGroupChats, saveGroupChats, type GroupChatEntry } from './groupChatRequests';

/** 返回群聊列表和单条新增、编辑、移除动作；请求失败时保留编辑状态并提供错误。 */
export function useGroupChats() {
  const [entries, setEntries] = useState<GroupChatEntry[]>();
  const [editing, setEditing] = useState<GroupChatEntry>();
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');

  useEffect(() => {
    loadGroupChats().then(setEntries).catch(err => setError(err.message));
  }, []);

  function edit(entry: GroupChatEntry = { alias: '', group_id: '' }) {
    setEditing(entry);
    setNotice('');
    setError('');
  }

  function cancel() {
    setEditing(undefined);
    setError('');
  }

  async function persist(next: GroupChatEntry[], message: string) {
    setBusy(true);
    setError('');
    try {
      setEntries(await saveGroupChats(next));
      setEditing(undefined);
      setNotice(message);
    } catch (err) { setError((err as Error).message); }
    finally { setBusy(false); }
  }

  async function save(draft: GroupChatEntry) {
    if (!entries || !editing) return;
    const next = editing.alias ? entries.map(entry => entry.alias === editing.alias ? draft : entry) : [...entries, draft];
    await persist(next, '群聊通讯录已保存');
  }

  async function remove() {
    if (!entries || !editing?.alias) return;
    await persist(entries.filter(entry => entry.alias !== editing.alias), '已移除群聊映射');
  }

  return { entries, editing, busy, notice, error, edit, cancel, save, remove };
}
