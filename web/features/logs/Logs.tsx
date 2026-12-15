// 系统日志实时尾部、管理操作和 HTTP 访问记录的分类查询。
import { useEffect, useId, useRef, useState, type ReactNode } from 'react';
import { api, type Audit } from '../../shared/api/api';
import { Highlight, RecordControls, RecordFilters, RecordJson, RecordJsonContent, useRecordList } from '../records/RecordFilters';
import { Badge, Button, ListFeedback, Loading } from '../../shared/ui/controls';

type SystemEntry = { id: number; time: string; level: string; message: string };
type AccessEntry = { id: number; time: string; method: string; path: string; status: number; duration_ms: number };
const actions: Record<string, string> = {
  'person.create': '新增人员', 'person.update': '修改人员',
  'config.reload': '加载宿主机配置', 'config.save': '保存 YAML 配置',
  'config.rollback': '回滚配置', 'config.export': '导出配置',
  'source.create': '添加事件源', 'source.rotate': '更换事件源密钥',
  'source.update': '修改事件源设置',
  'source.enable': '启用事件源', 'source.disable': '停用事件源',
  'rule.enable': '启用推送规则', 'rule.disable': '停用推送规则', 'rule.update': '修改推送规则',
  'rules.update': '保存路由规则',
  'template.create': '新增消息模板', 'template.update': '修改消息模板',
  'group_chats.update': '更新群聊通讯录',
  'retry.update': '修改重试策略', 'delivery.resend': '补发投递任务', 'retention.update': '修改历史留存期限',
  'events.replay': '确认事件重放',
  'notification_control.close': '关闭通知', 'notification_control.pause': '暂停投递',
  'notification_control.open': '开启通知或恢复投递',
  channel_create: '新增渠道', channel_update: '修改渠道', channel_test: '测试发送',
  'rules.simulate': '模拟规则', 'rules.test': '规则测试发送', 'templates.test': '模板测试发送',
  'nwt.create': '新增内网通实例', 'nwt.update': '修改内网通实例', 'nwt.rotate_token': '更换内网通令牌',
  'nwt.health': '检查内网通连接', 'nwt.test_send': '测试内网通发送',
  setup: '初始化网关', login: '登录', logout: '退出', settings: '修改网关名称', log_settings: '修改日志脱敏字段',
  'development.download': '下载开发包', 'records.export': '导出记录',
  backup: '创建备份', restore: '恢复备份', 'restore.retry': '确认再次尝试恢复的投递任务',
};
const categories = ['系统日志', '操作日志', '访问日志'];

function time(iso: string) {
  return new Date(iso).toLocaleString('zh-CN', { hour12: false });
}

function LogRow({ record, keyword, columns, children }: {
  record: unknown; keyword: string; columns: number; children: (disclosure: ReactNode) => ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const detailId = useId();
  return <>
    <tr>{children(<button type="button" className="plain log-json-toggle" aria-expanded={open}
      aria-controls={detailId} onClick={() => setOpen(!open)}>记录 JSON</button>)}</tr>
    {/* 详情不是摘要列的内容；独占一行，展开时不会挤压或撑大摘要列。 */}
    <tr hidden={!open} className="log-detail" id={detailId}>
      <td colSpan={columns}>
        <div className="record-json"><RecordJsonContent record={record} keyword={keyword} open={open} /></div>
      </td>
    </tr>
  </>;
}

function AuditCells({ entry, keyword, disclosure }: { entry: Audit; keyword: string; disclosure?: ReactNode }) {
  return <>
    <td className="log-time"><time dateTime={entry.time}>{time(entry.time)}</time></td>
    <td><Highlight text={entry.actor} keyword={keyword} /></td>
    <td>{entry.action === 'delivery.resend'
      ? <span>{actions[entry.action]}</span> : <Highlight text={actions[entry.action] || entry.action} keyword={keyword} />}
      {entry.action.startsWith('notification_control.') && entry.details && typeof entry.details === 'object' && 'cancelled' in entry.details && <>
        {' · '}{({ global: '全局', source: '事件源', event_type: '事件类型', channel: '渠道', rule: '规则' } as Record<string, string>)[String(entry.details.scope)]}
        {entry.details.key ? ` · ${entry.details.key}` : ''}
        {entry.action === 'notification_control.close' && ` · 取消 ${entry.details.cancelled} 个任务`}
      </>}
      {entry.action === 'delivery.resend' && entry.details && typeof entry.details === 'object' && 'queued' in entry.details && Array.isArray(entry.details.queued) && Array.isArray(entry.details.skipped) && <details>
        <summary>已排队 {entry.details.queued.length} 项，跳过 {entry.details.skipped.length} 项</summary>
        {entry.details.scope.trace_id && <div>追踪 ID：<code>{entry.details.scope.trace_id}</code></div>}
        {entry.details.queued.map(id => <div key={id}>已排队：<code>{id}</code></div>)}
        {entry.details.skipped.map(item => <div key={item.delivery_id}>已跳过：<code>{item.delivery_id}</code></div>)}
      </details>}
      {disclosure}
    </td>
    <td><Badge tone={entry.success === true ? 'success' : entry.success === false ? 'danger' : 'neutral'}>
      {entry.success === true ? '成功' : entry.success === false ? '失败' : '***'}</Badge></td>
  </>;
}

/** 返回操作表；searchable 启用完整查询工具栏，读取失败时就地提示。 */
export function AuditTable({ searchable = false }: { searchable?: boolean }) {
  const list = useRecordList<Audit>('admin/audit', { paged: searchable, live: searchable });
  return <>
    {searchable && <><RecordFilters kind="audit" onApply={list.apply} /><RecordControls list={list} /></>}
    {list.error && <p role="alert">{list.error}</p>}
    <ListFeedback rows={list.rows} error={list.error} loading="正在加载操作记录…" empty="暂无操作记录" />
    {!!list.rows?.length && <div className="log-table table-scroll" role="region" aria-label="操作记录表" tabIndex={0}>
      <table className="audit-table">
        <thead><tr><th scope="col" className="log-time">时间</th><th scope="col" className="audit-actor">账号</th>
          <th scope="col">操作</th><th scope="col" className="log-status">结果</th></tr></thead>
        <tbody>{list.rows.map(entry => searchable
          ? <LogRow key={entry.id} record={entry} keyword={list.keyword} columns={4}>
            {disclosure => <AuditCells entry={entry} keyword={list.keyword} disclosure={disclosure} />}
          </LogRow>
          : <tr key={entry.id}><AuditCells entry={entry} keyword={list.keyword} /></tr>)}</tbody>
      </table>
    </div>}
  </>;
}

function AccessTable() {
  const list = useRecordList<AccessEntry>('admin/logs/access');
  return <>
    <RecordFilters kind="access" onApply={list.apply} />
    <RecordControls list={list} />
    {list.error && <p role="alert">{list.error}</p>}
    <ListFeedback rows={list.rows} error={list.error} loading="正在加载访问日志…" empty="暂无访问日志" />
    {!!list.rows?.length && <div className="log-table table-scroll" role="region" aria-label="访问日志表" tabIndex={0}>
      <table className="access-table">
        <thead><tr><th scope="col" className="log-time">时间</th><th scope="col" className="access-method">方法</th>
          <th scope="col">路径</th><th scope="col" className="log-status">状态</th><th scope="col" className="access-duration">耗时</th></tr></thead>
        <tbody>{list.rows.map(row => <LogRow key={row.id} record={row} keyword={list.keyword} columns={5}>
          {disclosure => <>
            <td className="log-time"><time dateTime={row.time}>{time(row.time)}</time></td><td>{row.method}</td>
            <td><code><Highlight text={row.path} keyword={list.keyword} /></code>{disclosure}</td>
            <td><Badge tone={row.status >= 500 ? 'danger' : row.status >= 400 ? 'warning' : 'neutral'}>{row.status}</Badge></td>
            <td className="numeric access-duration">{row.duration_ms} ms</td>
          </>}
        </LogRow>)}</tbody>
      </table>
    </div>}
  </>;
}

function SystemLog() {
  const box = useRef<HTMLDivElement>(null);
  const list = useRecordList<SystemEntry>('admin/logs/system', { interval: 1000 });
  const latest = list.rows?.[0]?.id;
  useEffect(() => {
    if (!list.paused && list.page === 1 && box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [latest, list.paused, list.page]);
  return <>
    <RecordFilters kind="system" onApply={list.apply} />
    <RecordControls list={list} system />
    {list.error && <p role="alert">{list.error}</p>}
    <ListFeedback rows={list.rows} error={list.error} loading="正在加载系统日志…" empty="暂无系统日志" />
    <div className="system-stream" role="log" aria-label="系统日志" tabIndex={0} ref={box}>
      {list.rows?.slice().reverse().map(row => <div key={row.id}>
        <time dateTime={row.time}>{time(row.time)}</time>
        <Badge tone={row.level === 'ERROR' ? 'danger' : 'neutral'}>{row.level}</Badge>
        <span className="log-message"><Highlight text={row.message} keyword={list.keyword} /></span>
        <RecordJson record={row} keyword={list.keyword} />
      </div>)}
    </div>
  </>;
}

type LogSettings = { sensitive_fields: string[] };

function SensitiveFields({ onSaved }: { onSaved: () => void }) {
  const [saved, setSaved] = useState<string>();
  const [fields, setFields] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [updated, setUpdated] = useState(false);
  function apply(settings: LogSettings) {
    const text = settings.sensitive_fields.join(', ');
    setSaved(text);
    setFields(text);
  }
  useEffect(() => {
    api<LogSettings>('admin/logs/settings').then(apply).catch(err => setError(err.message));
  }, []);
  return <section>
    <form onSubmit={async event => {
      event.preventDefault();
      setBusy(true);
      setError('');
      try {
        const sensitive_fields = fields.split(/[,，]/).map(name => name.trim()).filter(Boolean);
        apply(await api<LogSettings>('admin/logs/settings', 'PUT', { sensitive_fields }));
        setUpdated(true);
        onSaved();
      } catch (err) { setError((err as Error).message); }
      finally { setBusy(false); }
    }}>
      <label>额外敏感字段<input value={fields} disabled={busy || saved === undefined}
        placeholder="多个字段名用逗号分隔" onChange={event => {
          setFields(event.target.value);
          setUpdated(false);
        }} /></label>
      <Button busy={busy} disabled={saved === undefined || saved === fields}>保存字段</Button>
    </form>
    {error && <div role="alert">{error}</div>}
    {!error && saved === undefined && <Loading>正在读取脱敏字段…</Loading>}
    {updated && <div role="status" className="success">脱敏字段已保存</div>}
  </section>;
}

function RetentionSettings({ onSaved }: { onSaved: () => void }) {
  const [saved, setSaved] = useState<number>();
  const [days, setDays] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [updated, setUpdated] = useState(false);
  type Settings = { retention_days: number };
  function apply(settings: Settings) {
    setSaved(settings.retention_days);
    setDays(String(settings.retention_days));
  }
  useEffect(() => {
    api<Settings>('admin/logs/retention').then(apply).catch(err => setError(err.message));
  }, []);
  return <section>
    <form onSubmit={async event => {
      event.preventDefault();
      setBusy(true);
      setError('');
      try {
        apply(await api<Settings>('admin/logs/retention', 'PUT', { retention_days: Number(days) }));
        setUpdated(true);
        onSaved();
      } catch (err) { setError((err as Error).message); }
      finally { setBusy(false); }
    }}>
      <label>历史留存天数<input type="number" min="1" step="1" required value={days}
        disabled={busy || saved === undefined} onChange={event => {
          setDays(event.target.value);
          setUpdated(false);
        }} /></label>
      <Button busy={busy} disabled={saved === undefined || saved === Number(days)}>保存留存设置</Button>
    </form>
    <p>到期历史将自动清理，未完成任务及其关联记录不受影响。</p>
    {error && <div role="alert">{error}</div>}
    {!error && saved === undefined && <Loading>正在读取留存设置…</Loading>}
    {updated && <div role="status" className="success">留存设置已保存</div>}
  </section>;
}

/** 返回分类日志及留存设置；无需参数，读取失败时就地提示，系统日志自动重试。 */
export function Logs() {
  const [category, setCategory] = useState(categories[0]);
  const [revision, setRevision] = useState(0);
  return <>
    <section className="logs">
      <div className="log-toolbar">
        <div role="group" aria-label="日志分类">{categories.map(name => <button key={name}
          aria-pressed={category === name} onClick={() => setCategory(name)}>{name}</button>)}</div>
      </div>
      {category === '系统日志' && <SystemLog key={revision} />}
      {category === '操作日志' && <AuditTable key={revision} searchable />}
      {category === '访问日志' && <AccessTable key={revision} />}
    </section>
    <SensitiveFields onSaved={() => setRevision(current => current + 1)} />
    <RetentionSettings onSaved={() => setRevision(current => current + 1)} />
  </>;
}
