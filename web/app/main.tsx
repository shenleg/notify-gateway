// 管理入口：按服务端会话选择首次接管、登录或后台，不持久化表单数据。
import { useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { api, type Session } from '../shared/api/api';
import { Admin } from './Admin';
import { Access } from '../features/access/Access';
import { Icon } from '../shared/ui/Icon';
import { Loading } from '../shared/ui/controls';

function App() {
  const [session, setSession] = useState<Session>();
  const [error, setError] = useState(false);
  useEffect(() => { api<Session>('session').then(setSession).catch(() => setError(true)); }, []);
  if (!session) return <main className="access">{error
    ? <p role="alert">无法连接网关，请刷新页面重试。</p>
    : <Loading>正在连接通知网关…</Loading>}</main>;
  if (session.username) return <Admin username={session.username}
    logout={() => setSession({ initialized: true, username: null })} />;
  return <main className="access">
    <section>
      <div className="brand"><span className="brand-symbol"><Icon name="channel" /></span>通知网关</div>
      <Access setup={!session.initialized} done={username => setSession({ initialized: true, username })} />
    </section>
  </main>;
}

createRoot(document.getElementById('root')!).render(<App />);
