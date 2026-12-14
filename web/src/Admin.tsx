// 受保护的网关设置和操作记录，共用后端持久化状态。
import { useEffect, useState } from 'react';
import { Channels } from './Channels';
import { Sources } from './Sources';
import { Events } from './Events';
import { api, type Audit } from './api';

const labels: Record<string, string> = {
  'source.create': '添加事件源', 'source.rotate': '更换事件源密钥',
  'source.enable': '启用事件源', 'source.disable': '停用事件源',
  setup: '初始化网关', login: '登录', logout: '退出', settings: '修改网关名称',
  channel_create: '新增渠道', channel_update: '修改渠道', channel_test: '测试发送',
};

/** 为 username 呈现管理页；会话注销成功后调用 logout，操作错误就地显示。 */
export function Admin({ username, logout }: { username: string; logout: () => void }) {
  const [name, setName] = useState('');
  const [saved, setSaved] = useState('');
  const [audit, setAudit] = useState<Audit[]>([]);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  async function run(task: () => Promise<void>) {
    setBusy(true);
    setError('');
    try { await task(); }
    catch (err) { setError((err as Error).message); }
    finally { setBusy(false); }
  }
  async function load() {
    const settings = await api<{ gateway_name: string }>('admin/settings');
    setSaved(settings.gateway_name);
    setName(settings.gateway_name);
    setAudit(await api<Audit[]>('admin/audit'));
  }
  useEffect(() => { void run(load); }, []);
  return <main className="admin">
    <header>
      <div className="brand"><i aria-hidden="true" />{saved}</div>
      <span>{username}</span>
      <button className="plain" onClick={() => run(async () => {
        await api('admin/logout', 'POST'); logout();
      })}>退出登录</button>
    </header>
    <h1>网关管理</h1>
    {error && <p role="alert">{error}</p>}
    <section>
      <form onSubmit={event => {
        event.preventDefault();
        void run(async () => {
          await api('admin/settings', 'PUT', { gateway_name: name.trim() });
          await load();
        });
      }}>
        <label>网关名称<input required maxLength={64} value={name} disabled={busy}
          onChange={event => setName(event.target.value)} /></label>
        <button disabled={busy || !name.trim() || name.trim() === saved}>保存名称</button>
      </form>
    </section>
    <Channels />
    <Sources />
    <Events />
    <section>
      <h2>操作记录</h2>
      <table>
        <thead><tr><th>时间</th><th>账号</th><th>操作</th><th>结果</th></tr></thead>
        <tbody>{audit.map(entry => <tr key={entry.id}>
          <td>{new Date(entry.time).toLocaleString('zh-CN')}</td>
          <td>{entry.actor}</td><td>{labels[entry.action] || entry.action}</td>
          <td className={entry.success ? 'success' : 'failed'}>{entry.success ? '成功' : '失败'}</td>
        </tr>)}</tbody>
      </table>
    </section>
  </main>;
}
