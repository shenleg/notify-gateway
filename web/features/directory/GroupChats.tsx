// 群聊通讯录默认显示清单，只在新增或编辑时呈现单条表单。
import { MessagesSquare, Pencil, Plus, Trash2 } from 'lucide-react';
import { useState } from 'react';
import { Button, ListFeedback } from '../../shared/ui/controls';
import { ConfirmDialog } from '../../shared/ui/overlays';
import { CatalogRow, PanelHeading } from '../../shared/ui/workspace';
import type { GroupChatEntry } from './groupChatRequests';
import { useGroupChats } from './useGroupChats';

function GroupChatForm({ initial, busy, error, save, cancel, remove }: {
  initial: GroupChatEntry; busy: boolean; error: string; save: (draft: GroupChatEntry) => Promise<void>;
  cancel: () => void; remove: () => Promise<void>;
}) {
  const [draft, setDraft] = useState(initial);
  const [confirm, setConfirm] = useState(false);

  return <>
    <PanelHeading title={initial.alias ? '编辑群聊' : '新增群聊'} icon={MessagesSquare} />
    <form className="group-editor" onSubmit={event => { event.preventDefault(); void save(draft); }}>
      <div className="person-fields">
        <label className="flex-1">群聊别名<input required maxLength={128} value={draft.alias} disabled={busy}
          onChange={e => setDraft({ ...draft, alias: e.target.value })} /></label>
        <label className="flex-1">原始群聊 ID<input required maxLength={4096} value={draft.group_id} disabled={busy}
          onChange={e => setDraft({ ...draft, group_id: e.target.value })} /></label>
      </div>
      <div className="flex flex-wrap justify-end gap-2.5">
        {initial.alias && <Button type="button" variant="ghost" className="mr-auto" disabled={busy}
          onClick={() => setConfirm(true)}><Trash2 aria-hidden="true" />移除映射</Button>}
        <Button type="button" variant="ghost" disabled={busy} onClick={cancel}>取消</Button>
        <Button type="submit" busy={busy} disabled={!draft.alias.trim() || !draft.group_id.trim()}>保存通讯录</Button>
      </div>
    </form>
    {error && !confirm && <p role="alert">{error}</p>}
    <ConfirmDialog open={confirm} title="移除群聊映射？" confirm="确认移除" busy={busy}
      onClose={() => setConfirm(false)} onConfirm={() => void remove()}>
      引用「{initial.alias}」的通知规则将无法投递到这个群聊。
      {error && <p role="alert">{error}</p>}
    </ConfirmDialog>
  </>;
}

/** 显示群聊列表，新增或编辑时切换到单条表单；请求错误在当前视图显示。 */
export function GroupChats() {
  const { entries, editing, busy, notice, error, edit, cancel, save, remove } = useGroupChats();

  return <section className="desk-panel">
    {editing ? <GroupChatForm initial={editing} busy={busy} error={error} save={save} cancel={cancel} remove={remove} /> : <>
      <PanelHeading title="群聊列表" icon={MessagesSquare}
        actions={<Button type="button" disabled={!entries} onClick={() => edit()}><Plus aria-hidden="true" />添加群聊</Button>} />
      <ListFeedback rows={entries} error={error} loading="正在读取群聊通讯录…" empty="暂无群聊，可添加群聊别名和原始群聊 ID。" />
      <div className="catalog-list">{entries?.map(entry => <CatalogRow key={entry.alias} title={entry.alias}
        label={entry.alias} icon={MessagesSquare} description={<>原始群聊 ID：<code>{entry.group_id}</code></>}
        actions={<Button type="button" variant="secondary" onClick={() => edit(entry)}><Pencil aria-hidden="true" />编辑</Button>} />)}</div>
      {notice && <p role="status">{notice}</p>}
      {error && <p role="alert">{error}</p>}
    </>}
  </section>;
}
