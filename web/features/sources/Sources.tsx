// 管理事件源实例；当前凭据只在编辑抽屉中按需读取。
import { Cable, CircleAlert, GitBranch, Network, Pencil, Radio } from 'lucide-react';
import { CatalogRow, PanelHeading } from '../../shared/ui/workspace';
import { useEffect, useState } from 'react';
import { api } from '../../shared/api/api';
import { GiteaSourceForm } from './GiteaSourceForm';
import { SourceCredentials } from './SourceCredentials';
import { InboundForm, type Mapping } from './InboundForm';
import { AdapterForm, type Manifest } from '../../shared/adapters/AdapterForm';
import { Badge, Button, Empty, Loading } from '../../shared/ui/controls';
import { InstanceDeleteButton } from '../../shared/ui/InstanceDeleteButton';
import { Drawer } from '../../shared/ui/overlays';

type Source = { id: string; type: string; name: string; enabled: boolean; settings?: Fields; mapping?: Mapping };
type Fields = Record<string, string>;
type SourceManifest = Manifest & { events: Fields; rule_fields: Fields; template_variables: Fields };
type Catalog = { adapters: SourceManifest[]; errors: Fields };

function Descriptions({ title, fields }: { title: string; fields: Fields }) {
  return <div><strong>{title}</strong>
    {Object.entries(fields).map(([key, description]) => <div key={key}><code>{key}</code> · {description}</div>)}
  </div>;
}

/** 展示实例、接入说明和配置表单；无需参数，返回管理区域，请求错误就地提示。 */
export function Sources() {
  const [catalog, setCatalog] = useState<Catalog>({ adapters: [], errors: {} });
  const [items, setItems] = useState<Source[]>([]);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [editing, setEditing] = useState<Source>();
  const [saved, setSaved] = useState('');

  async function run(task: () => Promise<void>) {
    setBusy(true);
    setError('');
    setSaved('');
    try {
      await task();
      setItems(await api<Source[]>('admin/sources'));
    } catch (err) { setError((err as Error).message); }
    finally { setBusy(false); }
  }
  useEffect(() => { void run(async () => setCatalog(await api<Catalog>('admin/sources/adapters'))); }, []);

  async function save(path: string, method: string, values: object) {
    setBusy(true);
    setSaved('');
    try {
      await api(path, method, values);
      setItems(await api<Source[]>('admin/sources'));
    } finally { setBusy(false); }
  }

  async function saveEdit(values: object) {
    if (!editing) return;
    await save(`admin/sources/${editing.id}`, 'PATCH', values);
    setSaved(editing.id);
    setEditing(undefined);
  }
  const editAdapter = catalog.adapters.find(entry => entry.id === editing?.type);
  const credentialLabels = editing?.type === 'gitea' ? { secret: '当前 Webhook 密钥' }
    : editing?.mapping ? { secret: '当前认证凭据' }
      : Object.fromEntries(Object.entries(editAdapter?.settings ?? {}).flatMap(([key, field]) =>
        field.sensitive ? [[key, `当前${field.label}`]] : []));

  return <div className="panel-stack sources-workspace">
    {Object.keys(catalog.errors).length > 0 && <section className="desk-panel sources">
      <PanelHeading title="外置来源加载异常" icon={CircleAlert} />
      {Object.entries(catalog.errors).map(([folder, message]) => <p className="failed" key={folder}>
        {folder} · {message}
      </p>)}
    </section>}
    {error && <p role="alert">{error}</p>}
    <section className="desk-panel sources catalog-list">
      <PanelHeading title="已配置的事件源" icon={Radio} />
      {busy && !items.length && <Loading>正在读取事件源…</Loading>}
      {!busy && !error && !items.length && <Empty>尚未接入事件源，请在下方选择接入方式。</Empty>}
      {items.map(source => {
        const adapter = catalog.adapters.find(entry => entry.id === source.type);
        const missing = !source.mapping && !adapter && source.type !== 'gitea';
        const path = `admin/sources/${source.id}`;
        return <CatalogRow key={source.id} title={source.name} label={source.name}
          icon={source.type === 'gitea' ? GitBranch : Network}
          status={<Badge tone={source.enabled ? 'success' : 'neutral'}>{source.enabled ? '已启用' : '已停用'}</Badge>}
          description={<code>{location.origin}/hooks/{source.id}</code>}
          actions={<>
            {!missing && <Button variant="secondary" disabled={busy} onClick={() => {
              setSaved('');
              setEditing(source);
            }}><Pencil aria-hidden="true" />编辑</Button>}
            <Button variant="secondary" disabled={busy || (missing && !source.enabled)} onClick={() => run(async () => {
              await api(path, 'PATCH', { enabled: !source.enabled });
            })}>{source.enabled ? '停用' : '启用'}</Button>
            <InstanceDeleteButton kind="事件源" name={source.name} disabled={busy} onDelete={async () => {
              await api(`admin/sources/${encodeURIComponent(source.id)}`, 'DELETE');
              setItems(current => current.filter(item => item.id !== source.id));
            }} />
          </>}>
          {saved === source.id && <span role="status" className="success">事件源已保存</span>}
          {source.mapping ? <>
            <p>通用入站 Webhook · {Object.values(source.mapping.types).join('、')}</p>
            <p>规则和模板字段：{Object.keys(source.mapping.fields).map(k => `data.${k}`).join('、')}</p>
          </> : missing ? <p className="failed">{source.type} 未加载</p> : adapter ?
            <p>{adapter.name} · {adapter.version}</p> : <>
            <p>在 Gitea 添加原生 Webhook，选择 POST 和 <code>application/json</code>，填写与此实例一致的密钥。</p>
            <p>按需订阅 Push、Pull Request、Pull Request Review Request、Pull Request Review、Issues 或 Issue 指派事件。</p>
            <p>普通评论请按需订阅 Issue Comment、Pull Request Comment；评审事件不触发普通评论提醒。</p>
            <details>
              <summary>个人提醒的报文限制</summary>
              <p>创建 PR 时的预选名单是快照；评审请求提醒只使用独立的请求事件，撤销不提醒。</p>
              <p>评审报文没有稳定的业务事件标识。同一投递原样重复到达只处理一次；Gitea 历史重投会换投递标识，可能再次发送。</p>
              <p>Issue 指派只提供当前被指派人名单，不能判断本次新增了谁。指派个人提醒面向当前名单。</p>
            </details>
          </>}
        </CatalogRow>;
      })}
    </section>
    <div className="source-setup">
      {catalog.adapters.map(adapter => <section key={adapter.id} className="desk-panel sources" aria-label={adapter.name}>
        <PanelHeading title={`${adapter.name} · ${adapter.version}`} icon={Cable} />
        <p><code>{adapter.id}</code> · 接口 v{adapter.api_version} · 新实例默认停用</p>
        <details>
          <summary>字段与示例</summary>
          <Descriptions title="支持事件" fields={adapter.events} />
          <Descriptions title="规则字段" fields={adapter.rule_fields} />
          <Descriptions title="模板变量" fields={adapter.template_variables} />
          <pre>{JSON.stringify(adapter.example, null, 2)}</pre>
        </details>
        <AdapterForm manifest={adapter} submit="添加事件源" busy={busy}
          save={(name, settings) => save('admin/sources', 'POST', { name, type: adapter.id, settings })} />
      </section>)}
      <section className="desk-panel sources">
        <PanelHeading title="Gitea 事件源" icon={GitBranch} />
        <GiteaSourceForm busy={busy} save={values => save('admin/sources', 'POST', { type: 'gitea', ...values })} />
      </section>
      <section className="desk-panel sources" aria-label="通用入站 Webhook">
        <PanelHeading title="通用入站 Webhook" icon={Network} />
        <details>
          <summary>新建入站实例</summary>
          <InboundForm busy={busy} save={values => save('admin/sources', 'POST', values)} />
        </details>
      </section>
    </div>
    {editing && <Drawer open title="编辑事件源" closeLabel="关闭事件源编辑"
      onClose={() => { if (!busy) setEditing(undefined); }}>
      <div className="source-editor">
        {Object.keys(credentialLabels).length > 0 && <SourceCredentials key={editing.id} labels={credentialLabels}
          load={() => api<Fields>(`admin/sources/${editing.id}/credentials`, 'POST')} />}
        {editing.mapping ? <InboundForm busy={busy} initial={editing.mapping} auth={editing.settings?.auth}
          initialName={editing.name} save={saveEdit} />
          : editAdapter ? <AdapterForm busy={busy} manifest={editAdapter} initial={editing.settings}
            initialName={editing.name} submit="保存事件源" save={(name, settings) => saveEdit({ name, settings })} />
          : <GiteaSourceForm busy={busy} initialName={editing.name} save={saveEdit} />}
      </div>
    </Drawer>}
  </div>;
}
