// 统一后台导航与会话操作；页面使用本地锚点，刷新与前进后退都保留当前位置。
import { useEffect, useRef, useState } from 'react';
import { api } from '../shared/api/api';
import { Channels } from '../features/channels/Channels';
import { Config } from '../features/configuration/Config';
import { DeliveryRecords } from '../features/records/DeliveryRecords';
import { Events } from '../features/records/Events';
import { Development } from '../features/development/Development';
import { Logs } from '../features/logs/Logs';
import { Settings } from '../features/settings/Settings';
import { Button, Loading } from '../shared/ui/controls';
import { Icon } from '../shared/ui/Icon';
import { Overview } from '../features/overview/Overview';
import { GroupChats } from '../features/directory/GroupChats';
import { People } from '../features/directory/People';
import { Rules } from '../features/policies/Rules';
import { Sources } from '../features/sources/Sources';
import { Templates } from '../features/policies/Templates';

const groups = [
  { label: '运行', pages: [
    { id: 'overview', label: '概览', icon: 'overview', component: Overview },
    { id: 'events', label: '事件记录', icon: 'event', component: Events },
    { id: 'deliveries', label: '投递记录', icon: 'send', component: DeliveryRecords },
    { id: 'logs', label: '日志查询', icon: 'logs', component: Logs },
  ] },
  { label: '通知配置', pages: [
    { id: 'sources', label: '事件源', icon: 'source', component: Sources },
    { id: 'channels', label: '投递渠道', icon: 'channel', component: Channels },
    { id: 'rules', label: '通知规则', icon: 'rules', component: Rules },
    { id: 'templates', label: '消息模板', icon: 'template', component: Templates },
    { id: 'people', label: '人员目录', icon: 'people', component: People },
    { id: 'group-chats', label: '群聊通讯录', icon: 'group', component: GroupChats },
  ] },
  { label: '系统', pages: [
    { id: 'settings', label: '网关管理', icon: 'settings', component: Settings },
    { id: 'config', label: '配置管理', icon: 'config', component: Config },
    { id: 'development', label: '开发指南', icon: 'book', component: Development },
  ] },
] as const;
const pages = groups.flatMap(group => [...group.pages]);
const defaultPage = groups[2].pages[0];

/** 为 username 呈现当前管理页；注销成功后调用 logout，加载和注销错误就地显示。 */
export function Admin({ username, logout }: { username: string; logout: () => void }) {
  const [hash, setHash] = useState(location.hash);
  const [saved, setSaved] = useState('');
  const [error, setError] = useState('');
  const [loggingOut, setLoggingOut] = useState(false);
  const navigation = useRef<HTMLElement>(null);
  const current = pages.find(page => '#' + page.id === hash) ?? defaultPage;
  const group = groups.find(group => group.pages.some(page => page.id === current.id))!;
  const Page = current.component;
  useEffect(() => {
    const navigate = () => setHash(location.hash);
    window.addEventListener('hashchange', navigate);
    api<{ gateway_name: string }>('admin/settings').then(settings => setSaved(settings.gateway_name))
      .catch(err => setError(err.message));
    return () => window.removeEventListener('hashchange', navigate);
  }, []);
  useEffect(() => {
    const rail = navigation.current;
    const active = rail?.querySelector('[aria-current="page"]');
    if (!rail || !active || rail.scrollWidth <= rail.clientWidth) return;
    // 只滚动窄屏导航本身，打开深链或返回上一页时不改变主区的纵向位置。
    const item = active.getBoundingClientRect();
    const viewport = rail.getBoundingClientRect();
    if (item.left < viewport.left || item.right > viewport.right) {
      rail.scrollBy({ left: (item.left + item.right - viewport.left - viewport.right) / 2 });
    }
  }, [current.id]);
  return <div className="admin">
    <a className="skip-link" href="#admin-content" onClick={event => {
      event.preventDefault();
      document.getElementById('admin-content')?.focus();
    }}>跳到主内容</a>
    <aside className="sidebar">
      <div className="brand">
        <span className="brand-symbol"><Icon name="channel" /></span>
        <strong>{saved || '通知网关'}</strong>
      </div>
      <nav className="sidebar-nav" aria-label="后台导航" ref={navigation}>
        {groups.map(({ label, pages }) => <div className="nav-group" key={label} role="group" aria-label={label}>
          <div className="nav-label" aria-hidden="true">{label}</div>
          {pages.map(page => <a key={page.id} href={'#' + page.id} className="nav-link"
            aria-current={page === current ? 'page' : undefined}><Icon name={page.icon} />{page.label}</a>)}
        </div>)}
      </nav>
    </aside>
    <div className="workspace">
      <header className="topbar">
        <div className="breadcrumb"><span>{group.label}</span><i aria-hidden="true">/</i><strong>{current.label}</strong></div>
        <div className="account">
          <span className="account-name"><span className="account-symbol"><Icon name="people" /></span>{username}</span>
          <Button variant="secondary" busy={loggingOut} onClick={async () => {
            setLoggingOut(true);
            try {
              await api('admin/logout', 'POST');
              location.hash = '';
              logout();
            } catch (err) { setError((err as Error).message); }
            finally { setLoggingOut(false); }
          }}><Icon name="logout" />退出登录</Button>
        </div>
      </header>
      <main className={['events', 'deliveries', 'logs'].some(id => current.id === id)
        ? 'admin-page' : 'admin-page config-workspace'} id="admin-content" tabIndex={-1}>
        <h1>{current.label}</h1>
        {error && <p role="alert">{error}</p>}
        {saved || Page !== Settings ? <Page saved={saved} onSave={setSaved} />
          : !error && <Loading>正在读取网关设置…</Loading>}
      </main>
    </div>
  </div>;
}
