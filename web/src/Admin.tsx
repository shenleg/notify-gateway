// 统一后台导航与会话操作；页面使用本地锚点，刷新与前进后退都保留当前位置。
import { useEffect, useState } from 'react';
import { api } from './api';
import { Channels } from './Channels';
import { Config } from './Config';
import { Events } from './Events';
import { Logs, AuditTable } from './Logs';
import { People } from './People';
import { Rules } from './Rules';
import { Sources } from './Sources';
import { Templates } from './Templates';

const pages = [
  { id: 'settings', label: '网关管理', component: Settings },
  { id: 'sources', label: '事件源', component: Sources },
  { id: 'channels', label: '投递渠道', component: Channels },
  { id: 'people', label: '人员目录', component: People },
  { id: 'rules', label: '通知规则', component: Rules },
  { id: 'templates', label: '消息模板', component: Templates },
  { id: 'events', label: '事件记录', component: Events },
  { id: 'logs', label: '日志查询', component: Logs },
  { id: 'config', label: '配置管理', component: Config },
];

function Settings({ saved, onSave }: { saved: string; onSave: (name: string) => void }) {
  const [name, setName] = useState(saved);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  return <>
    <section>
      <form onSubmit={async event => {
        event.preventDefault();
        setBusy(true);
        setError('');
        try {
          const result = await api<{ gateway_name: string }>('admin/settings', 'PUT', { gateway_name: name.trim() });
          onSave(result.gateway_name);
          setName(result.gateway_name);
        } catch (err) { setError((err as Error).message); }
        finally { setBusy(false); }
      }}>
        <label>网关名称<input required maxLength={64} value={name} disabled={busy}
          onChange={event => setName(event.target.value)} /></label>
        <button disabled={busy || !name.trim() || name.trim() === saved}>保存名称</button>
      </form>
      {error && <p role="alert">{error}</p>}
    </section>
    <section>
      <h2>操作记录</h2>
      <AuditTable key={saved} />
    </section>
  </>;
}

/** 为 username 呈现当前管理页；注销成功后调用 logout，加载和注销错误就地显示。 */
export function Admin({ username, logout }: { username: string; logout: () => void }) {
  const [hash, setHash] = useState(location.hash);
  const [saved, setSaved] = useState('');
  const [error, setError] = useState('');
  const current = pages.find(page => '#' + page.id === hash) ?? pages[0];
  const Page = current.component;
  useEffect(() => {
    const navigate = () => setHash(location.hash);
    window.addEventListener('hashchange', navigate);
    api<{ gateway_name: string }>('admin/settings').then(settings => setSaved(settings.gateway_name))
      .catch(err => setError(err.message));
    return () => window.removeEventListener('hashchange', navigate);
  }, []);
  return <main className="admin">
    <header>
      <div className="brand"><i aria-hidden="true" />{saved || '通知网关'}</div>
      <span>{username}</span>
      <button className="plain" onClick={async () => {
        try {
          await api('admin/logout', 'POST');
          location.hash = '';
          logout();
        } catch (err) { setError((err as Error).message); }
      }}>退出登录</button>
    </header>
    <div className="workspace">
      <nav aria-label="后台导航">{pages.map(page => <a key={page.id} href={'#' + page.id}
        aria-current={page === current ? 'page' : undefined}>{page.label}</a>)}</nav>
      <div className="admin-page">
        <h1>{current.label}</h1>
        {error && <p role="alert">{error}</p>}
        {(saved || Page !== Settings) && <Page saved={saved} onSave={setSaved} />}
      </div>
    </div>
  </main>;
}
