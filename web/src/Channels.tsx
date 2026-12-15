// 管理出站 Webhook 和 SMTP 实例；编辑目标与测试目标分开，凭据只在提交时读取。
import { useEffect, useState } from 'react';
import { api } from './api';

type Base = { id: string; name: string; enabled: boolean };
type Channel = Base & ({ type: 'webhook'; url: string; auth: 'none' | 'bearer' }
  | { type: 'smtp'; host: string; port: number; sender: string;
      encryption: 'none' | 'starttls' | 'tls'; auth: 'none' | 'password' });

function endpoint(channel: Channel) {
  return channel.type === 'smtp' ? `${channel.host}:${channel.port}` : channel.url;
}
type TestRecord = {
  id: number; name: string; time: string; status: string; detail: string; http_status: number | null;
};
const empty: Channel = { id: '', type: 'webhook', name: '', url: '', enabled: false, auth: 'none' };

const emptySmtp: Channel = { id: '', type: 'smtp', name: '', host: '', port: 587, sender: '',
  enabled: false, auth: 'none', encryption: 'starttls' };

/** 展示和修改渠道、向显式选定的端点发送测试消息；请求失败时在本页显示原因。 */
export function Channels() {
  const [channels, setChannels] = useState<Channel[]>([]);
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
    setChannels(await api<Channel[]>('admin/channels'));
    setTests(await api<TestRecord[]>('admin/channels/tests'));
  }
  useEffect(() => { void run(load); }, []);

  function edit(channel?: Channel) {
    setTarget('');
    setAddress('');
    setError('');
    setEditing(channel);
  }

  return <section className="channels">
    <div className="channel-row">
      <h2>投递渠道</h2>
      {!editing && <div className="channel-actions">
        <button disabled={busy} onClick={() => edit(empty)}>新增 Webhook</button>
        <button disabled={busy} onClick={() => edit(emptySmtp)}>新增 SMTP</button>
      </div>}
    </div>
    {error && <p role="alert">{error}</p>}
    {editing ? <form onSubmit={event => {
      event.preventDefault();
      const data = new FormData(event.currentTarget);
      const { id, type, auth } = editing;
      void run(async () => {
        await api(id ? `admin/channels/${id}` : 'admin/channels', id ? 'PUT' : 'POST', {
          type, auth, name: String(data.get('name')).trim(), enabled: data.has('enabled'),
          ...(type === 'smtp' ? {
            host: String(data.get('host')).trim(), port: Number(data.get('port')),
            sender: String(data.get('sender')).trim(), encryption: data.get('encryption'),
            username: data.get('username') || undefined, password: data.get('password') || undefined,
          } : { url: String(data.get('url')).trim(), token: data.get('token') || undefined }),
        });
        edit();
        await load();
      });
    }}>
      <label>渠道名称<input name="name" defaultValue={editing.name} required maxLength={64} /></label>
      {editing.type === 'smtp' ? <>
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
        ...editing, auth: event.target.value === 'bearer' ? 'bearer' : 'none',
      })}>
        <option value="none">无认证</option><option value="bearer">Bearer</option>
      </select></label>
      {editing.auth === 'bearer' && <label>Bearer 令牌<input name="token" type="password"
        autoComplete="new-password" required={!editing.id}
        placeholder={editing.id ? '留空沿用原令牌，更换地址须重新填写' : ''} /></label>}
      </>}
      <label className="channel-enable"><input type="checkbox" name="enabled"
        defaultChecked={editing.enabled} />启用渠道</label>
      <div className="channel-actions">
        <button disabled={busy}>保存渠道</button>
        <button type="button" className="plain" disabled={busy} onClick={() => edit()}>取消</button>
      </div>
    </form> : <>
      {channels.map(channel => <div key={channel.id} className="channel-row">
        <div><strong>{channel.name}</strong> · {channel.enabled ? '已启用' : '已停用'}
          <div>{endpoint(channel)} · {channel.type === 'smtp' ? 'SMTP' : channel.auth === 'bearer' ? 'Bearer' : '无认证'}</div>
        </div>
        <button className="plain" aria-label={`编辑${channel.name}`} disabled={busy}
          onClick={() => edit(channel)}>编辑</button>
      </div>)}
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
          {channels.filter(item => item.enabled).map(item =>
            <option key={item.id} value={item.id}>{item.name} · {endpoint(item)}</option>)}
        </select></label>
        {smtpTarget && <label>测试收件邮箱<input type="email" required value={address}
          onChange={event => setAddress(event.target.value)} /></label>}
        <button disabled={busy || !target || (smtpTarget && !address.trim())}>发送测试消息</button>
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
