// 管理出站 Webhook 实例；编辑目标与测试目标分开，凭据只在提交时读取。
import { useEffect, useState } from 'react';
import { api } from './api';

type Channel = {
  id: string; type: 'webhook'; name: string; url: string; enabled: boolean; auth: 'none' | 'bearer';
};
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
        });
        edit();
        await load();
      });
    }}>
      <label>渠道名称<input name="name" defaultValue={editing.name} required maxLength={64} /></label>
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
      <label className="channel-enable"><input type="checkbox" name="enabled"
        defaultChecked={editing.enabled} />启用渠道</label>
      <div className="channel-actions">
        <button disabled={busy}>保存渠道</button>
        <button type="button" className="plain" disabled={busy} onClick={() => edit()}>取消</button>
      </div>
    </form> : <>
      {channels.map(channel => <div key={channel.id} className="channel-row">
        <div><strong>{channel.name}</strong> · {channel.enabled ? '已启用' : '已停用'}
          <div>{channel.url} · {channel.auth === 'bearer' ? 'Bearer' : '无认证'}</div>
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
