// 管理出站 Webhook 实例；编辑目标与测试目标分开，凭据只在提交时读取。
import { useEffect, useState } from 'react';
import { api } from './api';

type Protocol = {
  method?: 'POST' | 'PUT' | 'PATCH'; body_format?: 'json' | 'form' | 'text';
  headers?: Record<string, string>; body_template?: string; timeout_seconds?: number;
  signature_header?: string; success?: { field: string; value: string | boolean | number | null };
};
const authNames = { none: '无认证', bearer: 'Bearer', basic: 'Basic', header: '自定义认证头' };
type Channel = {
  id: string; type: 'webhook'; name: string; url: string; enabled: boolean;
  auth: keyof typeof authNames; auth_header?: string; protocol?: Protocol;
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

/** 展示和修改渠道、向显式选定的端点发送测试消息；请求失败时在本页显示原因。 */
export function Channels() {
  const [channels, setChannels] = useState<Channel[]>([]);
  const [tests, setTests] = useState<TestRecord[]>([]);
  const [editing, setEditing] = useState<Channel>();
  const [target, setTarget] = useState('');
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
    setChannels(await api<Channel[]>('admin/channels'));
    setTests(await api<TestRecord[]>('admin/channels/tests'));
  }
  useEffect(() => { void run(load); }, []);

  function edit(channel?: Channel) {
    setTarget('');
    setError('');
    setEditing(channel);
  }

  return <section className="channels">
    <div className="channel-row">
      <h2>出站 Webhook</h2>
      {!editing && <button disabled={busy} onClick={() => edit(empty)}>新增 Webhook</button>}
    </div>
    {error && <p role="alert">{error}</p>}
    {editing ? <form onSubmit={event => {
      event.preventDefault();
      const data = new FormData(event.currentTarget);
      const { id, type, auth } = editing;
      void run(async () => {
        await api(id ? `admin/channels/${id}` : 'admin/channels', id ? 'PUT' : 'POST', {
          type, auth, name: String(data.get('name')).trim(), url: String(data.get('url')).trim(),
          enabled: data.has('enabled'), token: data.get('token') || undefined,
          auth_header: data.get('auth_header') || undefined, username: data.get('username') || undefined,
          password: data.get('password') || undefined, signing_secret: data.get('signing_secret') || undefined,
          protocol: readProtocol(data),
        });
        edit();
        await load();
      });
    }}>
      <label>渠道名称<input name="name" defaultValue={editing.name} required maxLength={64} /></label>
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
      <label className="channel-enable"><input type="checkbox" name="enabled"
        defaultChecked={editing.enabled} />启用渠道</label>
      <div className="channel-actions">
        <button disabled={busy}>保存渠道</button>
        <button type="button" className="plain" disabled={busy} onClick={() => edit()}>取消</button>
      </div>
    </form> : <>
      {channels.map(channel => <div key={channel.id} className="channel-row">
        <div><strong>{channel.name}</strong> · {channel.enabled ? '已启用' : '已停用'}
          <div>{channel.url} · {authNames[channel.auth]}</div>
        </div>
        <button className="plain" aria-label={`编辑${channel.name}`} disabled={busy}
          onClick={() => edit(channel)}>编辑</button>
      </div>)}
      {channels.length > 0 && <form className="channel-test" onSubmit={event => {
        event.preventDefault();
        if (!target) return;
        void run(async () => {
          setTarget('');
          await api('admin/channels/test', 'POST', { channel_id: target });
          await load();
        });
      }}>
        <label>测试目标<select value={target} disabled={busy} required
          onChange={event => setTarget(event.target.value)}>
          <option value="">请选择已启用的端点</option>
          {channels.filter(item => item.enabled).map(item =>
            <option key={item.id} value={item.id}>{item.name} · {item.url}</option>)}
        </select></label>
        <button disabled={busy || !target}>发送测试消息</button>
      </form>}
      {tests.length > 0 && <div aria-live="polite">
        <h3>测试记录</h3>
        {tests.map(test => <div key={test.id} className="channel-row">
          <div>{test.name} · {new Date(test.time).toLocaleString('zh-CN')}</div>
          <span className={test.status === 'success' ? 'success' : 'failed'}>
            {test.detail}{test.http_status && ` · HTTP ${test.http_status}`}
          </span>
        </div>)}
      </div>}
    </>}
  </section>;
}
