// 共用服务端渲染结果，编辑草稿不覆盖内置模板或触发投递。
import { CopyPlus, Eye, FileText } from 'lucide-react';
import { PanelHeading } from '../../shared/ui/workspace';
import { useEffect, useState } from 'react';
import { api } from '../../shared/api/api';
import { TestSend } from './TestSend';
import type { History, Instance } from './ruleTypes';
import { Button, Loading } from '../../shared/ui/controls';

const channels = { webhook: 'Webhook', smtp: '邮件', lan: '内网通' };
type Channel = keyof typeof channels;
const kinds = Object.keys(channels) as Channel[];
type Draft = { body: string; overrides?: Partial<Record<Channel, string>>; subject?: string };
type Template = Draft & { id: string; name: string; builtin: boolean };
type Preview = { messages: Record<Channel, { body: string; subject?: string }> };
type Fields = Record<string, unknown>;
const path = 'admin/templates';

function variables(value: unknown, prefix = ''): [string, string][] {
  if (value && typeof value === 'object' && Object.keys(value).length) {
    return Object.entries(value).flatMap(([key, child]) => variables(child, prefix ? `${prefix}.${key}` : key));
  }
  return [[prefix, typeof value === 'string' ? value : JSON.stringify(value)]];
}

function PreviewPane({ draft, sample, changeSample, samples, history, library, instances }: {
  draft: Draft; sample: string; changeSample: (value: string) => void; samples: Record<string, Fields>;
  history: History[]; library: Template[]; instances: Instance[];
}) {
  const [preview, setPreview] = useState<{ value: Preview; draft: Draft; sample: string }>();
  const messages = preview?.draft === draft && preview.sample === sample ? preview.value.messages : undefined;
  const [error, setError] = useState('');
  const [historical, setHistorical] = useState<{ trace: string; fields: Fields }>();
  const [historyError, setHistoryError] = useState('');
  const example = samples[sample];
  useEffect(() => {
    setHistoryError('');
    if (example) return;
    let disposed = false;
    // 字段不依赖草稿。即使语法暂时无效，也要保留同一份脱敏数据供排查。
    api<Fields>(`${path}/history/${encodeURIComponent(sample)}`)
      .then(fields => { if (!disposed) setHistorical({ trace: sample, fields }); })
      .catch(err => { if (!disposed) setHistoryError(err.message); });
    return () => { disposed = true; };
  }, [sample, example]);
  useEffect(() => {
    setPreview(undefined);
    setError('');
    let disposed = false;
    // 合并连续键入；慢请求即使晚于新结果返回，也不应覆盖当前草稿的预览。
    const timer = window.setTimeout(async () => {
      try {
        const data = example ? { sample } : { trace_id: sample };
        const result = await api<Preview>(`${path}/preview`, 'POST', { ...data, draft });
        if (!disposed) setPreview({ value: result, draft, sample });
      } catch (err) { if (!disposed) setError((err as Error).message); }
    }, 220);
    return () => { disposed = true; window.clearTimeout(timer); };
  }, [draft, sample, example]);
  const fields = example ?? (historical?.trace === sample ? historical.fields : undefined);
  return <section className="desk-panel template-preview">
    <PanelHeading title="实时预览" icon={Eye} />
    <label>预览数据<select value={sample} onChange={e => changeSample(e.target.value)}>
      <optgroup label="示例事件">{Object.keys(samples).map(id => <option key={id} value={id}>
        示例 · {library.find(t => t.id === id)?.name}
      </option>)}</optgroup>
      {!!history.length && <optgroup label="历史事件">{history.map(item => <option key={item.trace_id} value={item.trace_id}>
        {new Date(item.received_at).toLocaleString('zh-CN')} · {item.repository || item.type} · {item.trace_id.slice(0, 8)}
      </option>)}</optgroup>}
    </select></label>
    <div aria-live="polite">
      {error && <p role="alert">{error}</p>}
      {messages && kinds.map(kind => <div className="template-result workspace-code" key={kind}>
        <h3>{channels[kind]}</h3>
        {kind === 'smtp' && <strong>{messages.smtp.subject}</strong>}
        <div>{messages[kind].body}</div>
      </div>)}
    </div>
    {messages && <TestSend instances={instances}
      send={target => api(`${path}/test`, 'POST', {
        draft, ...(example ? { sample } : { trace_id: sample }), target_channel_id: target,
      })} />}
    <details open><summary>可用字段</summary>
      {historyError && <p role="alert">{historyError}</p>}
      {fields && <dl>{variables(fields).map(([key, value]) => <div key={key}>
        <dt><code>{key}</code></dt><dd>{value}</dd>
      </div>)}</dl>}
    </details>
  </section>;
}

/** 显示模板库、编辑器和预览，无需参数；请求失败在当前区域展示，不抛出网络异常。 */
export function Templates() {
  const [library, setLibrary] = useState<Template[]>([]);
  const [samples, setSamples] = useState<Record<string, Fields>>({});
  const [history, setHistory] = useState<History[]>([]);
  const [instances, setInstances] = useState<Instance[]>([]);
  const [sample, setSample] = useState('gitea-push');
  const [selected, setSelected] = useState<Template>();
  const [draft, setDraft] = useState<Draft>({ body: '' });
  const [name, setName] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  function open(item: Template) {
    setSelected(item);
    setName(item.name);
    setDraft({ body: item.body, overrides: item.overrides, subject: item.subject });
    setSaved(false);
    setError('');
  }
  useEffect(() => {
    Promise.all([api<Template[]>(path), api<typeof samples>(`${path}/samples`), api<History[]>('admin/events'),
      api<Instance[]>('admin/channels')])
      .then(([items, examples, events, channels]) => {
        setLibrary(items);
        setSamples(examples);
        setHistory(events);
        setInstances(channels);
        open(items[0]);
      }).catch(err => setError(err.message));
  }, []);
  if (!selected) return error ? <p role="alert">{error}</p> : <Loading>正在读取消息模板…</Loading>;
  const locked = selected.builtin || busy;
  return <div className="templates workspace-split">
    <section className="desk-panel">
      <PanelHeading title="模板编辑" icon={FileText} />
      <div className="template-picker">
        <label>模板库<select value={selected.id} disabled={busy} onChange={e => {
          const item = library.find(t => t.id === e.target.value)!;
          open(item);
          if (item.id in samples) setSample(item.id);
        }}>
          {!selected.id && <option value="" disabled>新副本</option>}
          {library.map(t => <option key={t.id} value={t.id}>{t.builtin ? '内置' : '自定义'} · {t.name}</option>)}
        </select></label>
        {selected.id && <Button type="button" variant="secondary" disabled={busy} onClick={() =>
          open({ ...selected, ...draft, name: name.slice(0, 59) + ' 副本', id: '', builtin: false })}><CopyPlus aria-hidden="true" />创建副本</Button>}
      </div>
      <form onChange={() => { setSaved(false); setError(''); }} onSubmit={async e => {
        e.preventDefault();
        if (locked) return;
        setBusy(true);
        try {
          const id = selected.id;
          const item = await api<Template>(id ? `${path}/${id}` : path, id ? 'PUT' : 'POST', { ...draft, name });
          setLibrary(id ? library.map(t => t.id === id ? item : t) : [...library, item]);
          open(item);
          setSaved(true);
        } catch (err) { setError((err as Error).message); }
        finally { setBusy(false); }
      }}>
        {!selected.builtin && <label>模板名称<input value={name} disabled={busy} required maxLength={64}
          onChange={e => setName(e.target.value)} /></label>}
        <div className="template-field">
          <label htmlFor="template-body">通用正文</label>
          <textarea className="workspace-code" id="template-body" rows={5} value={draft.body} readOnly={locked} required
            onChange={e => setDraft({ ...draft, body: e.target.value })} />
        </div>
        <details><summary>模板语法</summary>
          <code>{'{{ actor | upper }}\n{{ branch | default("未知分支") }}\n{{ data.head_commit.timestamp | date("%Y-%m-%d") }}\n{% if actor %}{{ actor }}{% else %}匿名{% endif %}\n{% for c in data.commits %}{{ c.message | trim }}{% endfor %}'}</code>
          <p>用 upper、lower、trim 调整文本，<code>join("、")</code> 连接文本列表，default 提供默认值。</p>
        </details>
        {kinds.map(kind => <label key={kind}>{channels[kind]} 正文<textarea rows={2} readOnly={locked}
          placeholder="沿用通用正文" value={draft.overrides?.[kind] ?? ''} onChange={e => {
            const overrides = { ...draft.overrides };
            if (e.target.value) overrides[kind] = e.target.value;
            else delete overrides[kind];
            setDraft({ ...draft, overrides });
          }} /></label>)}
        <label>邮件主题<input value={draft.subject ?? ''} readOnly={locked} placeholder="事件通知"
          onChange={e => setDraft({ ...draft, subject: e.target.value })} /></label>
        {!selected.builtin && <Button busy={busy}>保存模板</Button>}
        {saved && <p role="status" className="success">模板已保存</p>}
        {error && <p role="alert">{error}</p>}
      </form>
    </section>
    <PreviewPane draft={draft} sample={sample} changeSample={setSample} samples={samples} history={history} library={library} instances={instances} />
  </div>;
}
