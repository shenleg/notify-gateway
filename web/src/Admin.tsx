// 统一后台导航与会话操作；页面使用本地锚点，刷新与前进后退都保留当前位置。
import { useEffect, useState } from 'react';
import { api } from './api';
import { Channels } from './Channels';
import { Config } from './Config';
import { DeliveryRecords } from './DeliveryRecords';
import { Events } from './Events';
import { Development } from './Development';
import { Logs, AuditTable } from './Logs';
import { NotificationControls } from './NotificationControls';
import { Overview } from './Overview';
import { GroupChats } from './GroupChats';
import { People } from './People';
import { Rules } from './Rules';
import { Sources } from './Sources';
import { Templates } from './Templates';

const pages = [
  { id: 'settings', label: '网关管理', component: Settings },
  { id: 'sources', label: '事件源', component: Sources },
  { id: 'channels', label: '投递渠道', component: Channels },
  { id: 'overview', label: '概览', component: Overview },
  { id: 'people', label: '人员目录', component: People },
  { id: 'group-chats', label: '群聊通讯录', component: GroupChats },
  { id: 'rules', label: '通知规则', component: Rules },
  { id: 'templates', label: '消息模板', component: Templates },
  { id: 'events', label: '事件记录', component: Events },
  { id: 'deliveries', label: '投递记录', component: DeliveryRecords },
  { id: 'logs', label: '日志查询', component: Logs },
  { id: 'config', label: '配置管理', component: Config },
  { id: 'development', label: '开发指南', component: Development },
];

const retryPolicyPath = 'admin/retry-policy';
type RetryPolicy = { intervals_seconds: number[] };

function RetrySettings({ onSave }: { onSave: () => void }) {
  const [saved, setSaved] = useState<string>();
  const [intervals, setIntervals] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  function apply(policy: RetryPolicy) {
    const value = policy.intervals_seconds.join(', ');
    setSaved(value);
    setIntervals(value);
  }

  useEffect(() => {
    api<RetryPolicy>(retryPolicyPath).then(apply).catch(err => setError(err.message));
  }, []);

  return <section>
    <form onSubmit={async event => {
      event.preventDefault();
      const parts = intervals.trim() ? intervals.split(/[,，]/).map(value => value.trim()) : [];
      const seconds = parts.map(Number);
      // 与 YAML 和管理接口使用相同的上限，避免无效输入落成空策略或长期积压。
      if (parts.length > 32 || parts.some((value, index) =>
        !/^\d+$/.test(value) || seconds[index] < 1 || seconds[index] > 86400)) {
        setError('最多填写 32 个间隔，每个为 1–86400 秒的整数，用逗号分隔。');
        return;
      }
      setError('');
      setBusy(true);
      try {
        apply(await api<RetryPolicy>(retryPolicyPath, 'PUT', { intervals_seconds: seconds }));
        onSave();
      } catch (err) { setError((err as Error).message); }
      finally { setBusy(false); }
    }}>
      <label>重试间隔（秒）<input value={intervals} disabled={busy || saved === undefined}
        aria-describedby="retry-intervals-hint" onChange={event => setIntervals(event.target.value)} /></label>
      <button disabled={busy || saved === undefined || intervals === saved}>保存重试策略</button>
    </form>
    <small id="retry-intervals-hint">按重试顺序用逗号分隔，留空停用后续调度。已安排的重试时间不变。</small>
    {error && <div role="alert">{error}</div>}
  </section>;
}

function Settings({ saved, onSave }: { saved: string; onSave: (name: string) => void }) {
  const [name, setName] = useState(saved);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [auditRevision, setAuditRevision] = useState(0);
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
    <NotificationControls onSave={() => setAuditRevision(current => current + 1)} />
    <RetrySettings onSave={() => setAuditRevision(current => current + 1)} />
    <section>
      <h2>操作记录</h2>
      <AuditTable key={`${saved}:${auditRevision}`} />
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
