// 管理内置及外置投递渠道实例；编辑目标与测试目标分开，凭据只在提交时读取。
import { Mail, MessageSquare, Network, Pencil, Plus } from 'lucide-react';
import { CatalogRow, ChoiceBar, PanelHeading } from '../../shared/ui/workspace';
import { useEffect, useState } from 'react';
import { AdapterFields, readAdapterSettings, type Manifest } from '../../shared/adapters/AdapterForm';
import { api } from '../../shared/api/api';
import { NwtChannels } from './NwtChannels';
import { Badge, Button, Empty, Loading } from '../../shared/ui/controls';

type Protocol = {
  method?: 'POST' | 'PUT' | 'PATCH'; body_format?: 'json' | 'form' | 'text';
  headers?: Record<string, string>; body_template?: string; timeout_seconds?: number;
  signature_header?: string; success?: { field: string; value: string | boolean | number | null };
};
const authNames = { none: '无认证', bearer: 'Bearer', basic: 'Basic', header: '自定义认证头' };
type Channel = {
  id: string; type: string; name: string; enabled: boolean;
  host?: string; port?: number; sender?: string; encryption?: 'none' | 'starttls' | 'tls';
  url?: string; auth?: keyof typeof authNames | 'password'; auth_header?: string;
  protocol?: Protocol; settings?: Record<string, string>;
};

function readProtocol(data: FormData): Protocol {
  const headers = String(data.get('headers')).trim();
  const field = String(data.get('success_field')).trim();
  const expected = String(data.get('success_value')).trim();
  let parsedHeaders;
  let value;
  try { parsedHeaders = headers ? JSON.parse(headers) : undefined; }
  catch { throw new Error('普通请求头须填写 JSON 对象'); }
  if (field || expected) {
    if (!field || !expected) throw new Error('成功字段路径和成功值须同时填写');
    try { value = JSON.parse(expected); }
    catch { throw new Error('成功值须填写有效的 JSON 标量'); }
  }
  const body = String(data.get('body_template'));
  return {
    method: data.get('method') as Protocol['method'], body_format: data.get('body_format') as Protocol['body_format'],
    timeout_seconds: Number(data.get('timeout_seconds')), headers: parsedHeaders,
    body_template: body || undefined, signature_header: String(data.get('signature_header')).trim() || undefined,
    success: field ? { field, value } : undefined,
  };
}
type TestRecord = {
  id: number; name: string; time: string; status: string; detail: string; http_status: number | null;
};
const empty: Channel = { id: '', type: 'webhook', name: '', url: '', enabled: false, auth: 'none' };

const emptySmtp: Channel = { id: '', type: 'smtp', name: '', host: '', port: 587, sender: '',
  enabled: false, auth: 'none', encryption: 'starttls' };

/** 按类型呈现渠道管理界面；无参数，子页面处理请求错误。 */
export function Channels() {
  const [kind, setKind] = useState<'webhook' | 'nwt'>('webhook');
  return <div className="panel-stack">
    <ChoiceBar label="渠道类型" value={kind} onChange={setKind} choices={[
      { value: 'webhook', label: '出站 Webhook 与外置渠道', icon: Network },
      { value: 'nwt', label: '内网通', icon: MessageSquare },
    ]} />
    {kind === 'nwt' ? <NwtChannels /> : <StandardChannels />}
  </div>;
}

function StandardChannels() {
  const [channels, setChannels] = useState<Channel[]>([]);
  const [catalog, setCatalog] = useState<{ adapters: Manifest[]; errors: Record<string, string> }>(
    { adapters: [], errors: {} },
  );
  const [tests, setTests] = useState<TestRecord[]>([]);
  const [editing, setEditing] = useState<Channel>();
  const [target, setTarget] = useState('');
  const [address, setAddress] = useState('');
  const smtpTarget = channels.some(item => item.id === target && item.type === 'smtp');
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState('');

  async function run(task: () => Promise<void>) {
    setError('');
    setBusy(true);
    try { await task(); }
    catch (err) { setError((err as Error).message); }
    finally { setBusy(false); }
  }
  async function load() {
    setChannels((await api<Channel[]>('admin/channels')).filter(item => item.type !== 'nwt'));
    setTests(await api<TestRecord[]>('admin/channels/tests'));
    setCatalog(await api('admin/channels/adapters'));
  }
  useEffect(() => { void run(load); }, []);

  function edit(channel?: Channel) {
    setTarget('');
    setAddress('');
    setError('');
    setEditing(channel);
  }

  const manifest = catalog.adapters.find(item => item.id === editing?.type);
  const available = (item: Channel) => item.type === 'webhook' || item.type === 'smtp'
    || catalog.adapters.some(a => a.id === item.type);
  const endpoint = (item: Channel) => item.type === 'smtp'
    ? `${item.host}:${item.port}` : item.url ?? item.settings?.address;

  return <section className="desk-panel channels">
    <PanelHeading icon={Network} title={editing ? (editing.id ? '编辑渠道' : '新增渠道') : '渠道实例'}
      actions={!editing && <>
        <Button disabled={busy} onClick={() => edit(empty)}><Plus aria-hidden="true" />新增 Webhook</Button>
        <Button variant="secondary" disabled={busy} onClick={() => edit(emptySmtp)}><Mail aria-hidden="true" />新增 SMTP</Button>
      </>} />
    {!editing && catalog.adapters.map(adapter => <div className="channel-row" key={adapter.id}>
      <div>{adapter.name} · {adapter.version}</div>
      <button disabled={busy} onClick={() => edit({ id: '', name: '', type: adapter.id, enabled: false })}>
        新增{adapter.name}
      </button>
    </div>)}
    {Object.entries(catalog.errors).map(([folder, detail]) =>
      <p key={folder} role="status">{folder} · {detail}</p>)}
    {error && <p role="alert">{error}</p>}
    {editing ? <form onSubmit={event => {
      event.preventDefault();
      const data = new FormData(event.currentTarget);
      const { id, type, auth } = editing;
      const common = { type, name: String(data.get('name')).trim(), enabled: data.has('enabled') };
      void run(async () => {
        await api(id ? `admin/channels/${id}` : 'admin/channels', id ? 'PUT' : 'POST', manifest
          ? { ...common, settings: readAdapterSettings(data, manifest) }
          : type === 'smtp' ? {
            ...common, auth, host: String(data.get('host')).trim(), port: Number(data.get('port')),
            sender: String(data.get('sender')).trim(), encryption: data.get('encryption'),
            username: data.get('username') || undefined, password: data.get('password') || undefined,
          } : {
            ...common, auth, url: String(data.get('url')).trim(), token: data.get('token') || undefined,
            auth_header: data.get('auth_header') || undefined, username: data.get('username') || undefined,
            password: data.get('password') || undefined, signing_secret: data.get('signing_secret') || undefined,
            protocol: readProtocol(data),
          });
        edit();
        await load();
      });
    }}>
      <label>渠道名称<input name="name" defaultValue={editing.name} required maxLength={64} /></label>
      {manifest ? <>
        <AdapterFields manifest={manifest} initial={editing.settings}
          secretHint="留空沿用原凭据，更换地址须重新填写" />
        <details><summary>请求示例</summary><pre>{JSON.stringify(manifest.example, null, 2)}</pre></details>
      </> : editing.type === 'smtp' ? <>
        <label>SMTP 服务器<input name="host" defaultValue={editing.host} required maxLength={253} /></label>
        <label>SMTP 端口<input name="port" type="number" min={1} max={65535} defaultValue={editing.port} required /></label>
        <label>加密方式<select name="encryption" defaultValue={editing.encryption}>
          <option value="starttls">STARTTLS</option><option value="tls">TLS</option><option value="none">不加密</option>
        </select></label>
        <label>发件邮箱<input name="sender" type="email" defaultValue={editing.sender} required /></label>
        <label>认证方式<select value={editing.auth} onChange={event => setEditing({
          ...editing, auth: event.target.value === 'password' ? 'password' : 'none',
        })}><option value="none">无认证</option><option value="password">用户名与密码</option></select></label>
        {editing.auth === 'password' && <>
          <label>SMTP 用户名<input name="username" autoComplete="off" required={!editing.id} /></label>
          <label>SMTP 密码<input name="password" type="password" autoComplete="new-password" required={!editing.id}
            placeholder={editing.id ? '两项留空沿用凭据' : ''} /></label>
        </>}
      </> : <>
      <label>接收地址<input type="url" name="url" defaultValue={editing.url} required
        placeholder="https://hooks.example/receive" maxLength={2048} /></label>
      <label>认证方式<select value={editing.auth} onChange={event => setEditing({
        ...editing, auth: event.target.value as Channel['auth'],
      })}>
        {Object.entries(authNames).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </select></label>
      {editing.auth === 'bearer' && <label>Bearer 令牌<input name="token" type="password"
        autoComplete="new-password" required={!editing.id}
        placeholder={editing.id ? '留空沿用原令牌，更换地址须重新填写' : ''} /></label>}
      {editing.auth === 'basic' && <>
        <label>Basic 用户名<input name="username" autoComplete="off" required={!editing.id} /></label>
        <label>Basic 密码<input name="password" type="password" autoComplete="new-password" required={!editing.id} /></label>
      </>}
      {editing.auth === 'header' && <>
        <label>认证头名称<input name="auth_header" defaultValue={editing.auth_header} required /></label>
        <label>认证头凭据<input name="token" type="password" autoComplete="new-password" required={!editing.id} /></label>
      </>}
      <details>
        <summary>请求协议</summary>
        <label>请求方法<select name="method" defaultValue={editing.protocol?.method ?? 'POST'}>
          <option>POST</option><option>PUT</option><option>PATCH</option>
        </select></label>
        <label>请求体格式<select name="body_format" defaultValue={editing.protocol?.body_format ?? 'json'}>
          <option value="json">JSON</option><option value="form">表单</option><option value="text">纯文本</option>
        </select></label>
        <label>超时（秒）<input name="timeout_seconds" type="number" min="1" max="60" required
          defaultValue={editing.protocol?.timeout_seconds ?? 5} /></label>
        <label>普通请求头<textarea name="headers" rows={2} placeholder={'{"X-Service":"build"}'}
          defaultValue={editing.protocol?.headers && JSON.stringify(editing.protocol.headers, null, 2)} /></label>
        <label>请求体模板<textarea name="body_template" rows={4} defaultValue={editing.protocol?.body_template}
          placeholder={'留空使用默认格式；JSON 或表单示例：{"text":"{{ message }}"}'} /></label>
        <label>签名头名称（HMAC-SHA256）<input name="signature_header" defaultValue={editing.protocol?.signature_header}
          placeholder="留空不签名" /></label>
        <label>签名密钥<input name="signing_secret" type="password" autoComplete="new-password" /></label>
        <label>成功字段路径<input name="success_field" defaultValue={editing.protocol?.success?.field}
          placeholder="留空仅检查 HTTP 2xx" /></label>
        <label>成功值（JSON）<input name="success_value"
          defaultValue={editing.protocol?.success && JSON.stringify(editing.protocol.success.value)} placeholder="true" /></label>
      </details>
      </>}
      <label className="channel-enable"><input type="checkbox" name="enabled"
        defaultChecked={editing.enabled} />启用渠道</label>
      <div className="channel-actions">
        <Button busy={busy}>保存渠道</Button>
        <button type="button" className="plain" disabled={busy} onClick={() => edit()}>取消</button>
      </div>
    </form> : <>
      {busy && !channels.length && <Loading>正在读取投递渠道…</Loading>}
      {!busy && !error && !channels.length && <Empty>尚未配置投递渠道。</Empty>}
      <div className="catalog-list">{channels.map(channel => <CatalogRow key={channel.id} title={channel.name}
        icon={channel.type === 'smtp' ? Mail : Network}
        status={<Badge tone={!available(channel) ? 'warning' : channel.enabled ? 'success' : 'neutral'}>
          {!available(channel) ? '适配器不可用' : channel.enabled ? '已启用' : '已停用'}</Badge>}
        description={<><code>{endpoint(channel)}</code>{channel.type === 'smtp' && ' · SMTP'}{channel.type === 'webhook' && ` · ${authNames[(channel.auth ?? 'none') as keyof typeof authNames]}`}</>}
        actions={<Button variant="secondary" aria-label={`编辑${channel.name}`} disabled={busy || !available(channel)}
          onClick={() => edit(channel)}><Pencil aria-hidden="true" />编辑</Button>} />)}</div>
      {channels.length > 0 && <form className="channel-test" onSubmit={event => {
        event.preventDefault();
        if (!target) return;
        void run(async () => {
          setTarget('');
          setAddress('');
          await api('admin/channels/test', 'POST', { channel_id: target, address: smtpTarget ? address.trim() : undefined });
          await load();
        });
      }}>
        <label>测试目标<select value={target} disabled={busy} required
          onChange={event => { setTarget(event.target.value); setAddress(''); }}>
          <option value="">请选择已启用的端点</option>
          {channels.filter(item => item.enabled && available(item)).map(item =>
            <option key={item.id} value={item.id}>{item.name} · {endpoint(item)}</option>)}
        </select></label>
        {smtpTarget && <label>测试收件邮箱<input type="email" required value={address}
          onChange={event => setAddress(event.target.value)} /></label>}
        <Button busy={busy} disabled={!target || (smtpTarget && !address.trim())}>发送测试消息</Button>
      </form>}
      {tests.length > 0 && <div aria-live="polite" className="panel-inset">
        <h3>测试记录</h3>
        {tests.map(test => <div key={test.id} className="channel-row">
          <div>{test.name} · {new Date(test.time).toLocaleString('zh-CN')}</div>
          <Badge tone={test.status === 'success' ? 'success' : 'danger'}>
            {test.detail}{test.http_status && ` · HTTP ${test.http_status}`}
          </Badge>
        </div>)}
      </div>}
    </>}
  </section>;
}
