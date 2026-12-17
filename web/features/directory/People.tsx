// 人员目录按实例维护来源账号，用历史事件的操作人核对当前归属，不产生投递。
import { Pencil, Plus, Search, Users, UserRound } from 'lucide-react';
import { CatalogRow, PanelHeading } from '../../shared/ui/workspace';
import { useEffect, useState } from 'react';
import { api } from '../../shared/api/api';
import { Button, Empty, Loading } from '../../shared/ui/controls';

type Source = { id: string; name: string };
type Account = { source_id: string; account: string };
type Contact = { name: string; email: string | null; lan_account: string | null };
type Person = Contact & { id: string; accounts: Account[] };
type History = { trace_id: string; source_id: string; type: string; actor?: string; received_at: string };
type Resolution = { status: 'unmapped' | 'ambiguous' } | (Contact & { status: 'mapped'; person_id: string });

function contacts(person: Contact) {
  return <div>{person.lan_account ? `内网通：${person.lan_account}` : '缺少内网通账号'}
    <br />{person.email ? `邮箱：${person.email}` : '缺少邮箱'}</div>;
}

function PersonForm({ initial, names, save, cancel, busy }: {
  initial: Person; names: Record<string, string>; save: (value: Person) => void; cancel: () => void; busy: boolean;
}) {
  const [draft, setDraft] = useState(initial);
  const accounts = draft.accounts;
  function change(index: number, patch: Partial<Account>) {
    setDraft({ ...draft, accounts: accounts.map((item, i) => i === index ? { ...item, ...patch } : item) });
  }
  return <form className="person-editor" onSubmit={event => { event.preventDefault(); save(draft); }}>
    <PanelHeading title={initial.id ? '编辑人员' : '新增人员'} icon={UserRound} />
    <div className="person-fields">
      <label>姓名<input required maxLength={64} value={draft.name} disabled={busy}
        onChange={e => setDraft({ ...draft, name: e.target.value })} /></label>
      <label>内网通账号<input value={draft.lan_account ?? ''} disabled={busy}
        onChange={e => setDraft({ ...draft, lan_account: e.target.value || null })} /></label>
      <label>邮箱<input type="email" value={draft.email ?? ''} disabled={busy}
        onChange={e => setDraft({ ...draft, email: e.target.value || null })} /></label>
    </div>
    {accounts.map((link, i) => <div key={i} className="person-fields">
      <label>事件源实例 {i + 1}<select required value={link.source_id} disabled={busy}
        onChange={e => change(i, { source_id: e.target.value })}>
        <option value="">请选择实例</option>
        {Object.entries(names).map(([id, name]) => <option value={id} key={id}>{name}</option>)}
      </select></label>
      <label>来源账号 {i + 1}<input required value={link.account} disabled={busy}
        onChange={e => change(i, { account: e.target.value })} /></label>
      <button className="plain" type="button" disabled={busy} onClick={() => setDraft({ ...draft,
        accounts: accounts.filter((_, n) => n !== i) })}>移除关联</button>
    </div>)}
    <div className="person-actions">
      <button type="button" className="plain" disabled={busy || !Object.keys(names).length}
        onClick={() => setDraft({ ...draft, accounts: [...accounts, { source_id: '', account: '' }] })}>添加来源账号</button>
      <button type="button" className="plain" onClick={cancel} disabled={busy}>取消</button>
      <Button busy={busy} disabled={!draft.name.trim()}>保存人员</Button>
    </div>
  </form>;
}

/** 返回人员目录与历史账号核对页，无需参数；加载、核对或保存失败时就地提示。 */
export function People() {
  const [people, setPeople] = useState<Person[]>([]);
  const [names, setNames] = useState<Record<string, string>>({});
  const [events, setEvents] = useState<History[]>([]);
  const [trace, setTrace] = useState('');
  const [result, setResult] = useState<Resolution>();
  const [editing, setEditing] = useState<Person>();
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState('');
  const selected = events.find(event => event.trace_id === trace);
  const link = selected?.actor && selected.actor !== '***'
    ? { source_id: selected.source_id, account: selected.actor } : undefined;

  useEffect(() => {
    Promise.all([api<Person[]>('admin/people'), api<Source[]>('admin/sources'), api<History[]>('admin/events')])
      .then(([directory, sources, history]) => {
        setPeople(directory);
        // 实例名称允许重名，编辑时必须能分辨两个同名实例。
        setNames(Object.fromEntries(sources.map(s => [s.id, sources.some(o => o.id !== s.id && o.name === s.name)
          ? `${s.name} · ${s.id}` : s.name])));
        setEvents(history);
      }).catch(err => setError(err.message)).finally(() => setBusy(false));
  }, []);

  async function check() {
    if (!link) return;
    setBusy(true);
    setError('');
    setResult(undefined);
    try { setResult(await api<Resolution>('admin/people/resolve', 'POST', link)); }
    catch (err) { setError((err as Error).message); }
    finally { setBusy(false); }
  }

  function create(account?: Account) {
    setError('');
    setEditing({ id: '', name: '', lan_account: null, email: null, accounts: account ? [account] : [] });
  }

  async function save({ id, ...value }: Person) {
    setBusy(true);
    setError('');
    try {
      const saved = await api<Person>(id ? `admin/people/${id}` : 'admin/people', id ? 'PUT' : 'POST', value);
      setPeople(id ? people.map(person => person.id === id ? saved : person) : [...people, saved]);
      setEditing(undefined);
      if (result) await check();
    } catch (err) { setError((err as Error).message); }
    finally { setBusy(false); }
  }

  return <div className="people panel-stack">
    <section className="desk-panel">
      <PanelHeading title="核对操作人" icon={Search} />
      <div className="person-fields">
        <label>历史事件<select aria-label="历史事件" value={trace} disabled={busy || !!editing}
          onChange={e => { setTrace(e.target.value); setResult(undefined); }}>
          <option value="">{events.length ? '选择最近的事件' : '暂无事件'}</option>
          {events.map(event => <option key={event.trace_id} value={event.trace_id}>
            {names[event.source_id] || event.source_id} · {event.actor || '无操作人'} · {event.type} · {new Date(event.received_at).toLocaleString('zh-CN')} · {event.trace_id}
          </option>)}
        </select></label>
        <Button busy={busy && !!link && !editing} disabled={!link || busy || !!editing} onClick={check}>核对归属</Button>
      </div>
      {selected && !link && <p>操作人缺失或已脱敏，无法核对。</p>}
      {result && <div className="person-result" role="status">
        <div>追踪 ID：<code>{trace}</code></div>
        {result.status === 'mapped' ? <><strong>{result.name}</strong>{contacts(result)}</>
          : result.status === 'ambiguous' ? '账号归属冲突，请检查人员目录' : <>
            未关联人员 <button className="plain" disabled={busy || !!editing} onClick={() => create(link)}>关联新人员</button>
          </>}
      </div>}
    </section>
    <section className="desk-panel">
      {editing ? <PersonForm initial={editing} names={names} busy={busy} save={save}
        cancel={() => { setEditing(undefined); setError(''); }} /> : <>
        <PanelHeading title="人员列表" icon={Users}
          actions={<Button disabled={busy} onClick={() => create()}><Plus aria-hidden="true" />新增人员</Button>} />
        {!people.length && busy && !error && <Loading>正在读取人员目录…</Loading>}
        {!people.length && !busy && !error && <Empty>暂无人员，可新增人员并关联事件源账号。</Empty>}
        <div className="catalog-list">{people.map(person => <CatalogRow key={person.id} title={person.name} icon={UserRound}
          description={<div className="person-contacts">
            <div>{person.accounts.length ? person.accounts.map(item => <div key={JSON.stringify(item)}>
              {names[item.source_id] || item.source_id} · {item.account}</div>) : '未关联来源账号'}</div>
            {contacts(person)}
          </div>}
          actions={<Button variant="secondary" disabled={busy} onClick={() => { setError(''); setEditing(person); }}>
            <Pencil aria-hidden="true" />编辑</Button>} />)}</div>
      </>}
      {error && <p role="alert">{error}</p>}
    </section>
  </div>;
}
