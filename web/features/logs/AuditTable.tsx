// 管理页审计表及日志查询复用的操作摘要。
import type { Audit } from '../../shared/api/api';
import { Badge, ListFeedback } from '../../shared/ui/controls';
import { Highlight, useRecordList } from '../records/RecordFilters';

const actions: Record<string, string> = {
  'person.create': '新增人员', 'person.update': '修改人员',
  'config.reload': '加载宿主机配置', 'config.save': '保存 YAML 配置',
  'config.rollback': '回滚配置', 'config.export': '导出配置',
  'source.create': '添加事件源', 'source.rotate': '更换事件源密钥',
  'source.update': '修改事件源设置', 'source.credentials.view': '查看事件源凭据',
  'source.enable': '启用事件源', 'source.disable': '停用事件源',
  'source.delete': '删除事件源', 'channel.delete': '删除投递渠道',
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

/** 返回操作名称、通知控制范围和补发结果；compact 省略仅在详情展开的补发清单。 */
export function AuditSummary({ entry, keyword, compact = false }: { entry: Audit; keyword: string; compact?: boolean }) {
  return <>
    {entry.action === 'delivery.resend'
      ? <span>{actions[entry.action]}</span> : <Highlight text={actions[entry.action] || entry.action} keyword={keyword} />}
      {entry.action.startsWith('notification_control.') && entry.details && typeof entry.details === 'object' && 'cancelled' in entry.details && <>
        {' · '}{({ global: '全局', source: '事件源', event_type: '事件类型', channel: '渠道', rule: '规则' } as Record<string, string>)[String(entry.details.scope)]}
        {entry.details.key ? ` · ${entry.details.key}` : ''}
        {entry.action === 'notification_control.close' && ` · 取消 ${entry.details.cancelled} 个任务`}
      </>}
      {!compact && entry.action === 'delivery.resend' && entry.details && typeof entry.details === 'object' && 'queued' in entry.details && Array.isArray(entry.details.queued) && Array.isArray(entry.details.skipped) && <details>
        <summary>已排队 {entry.details.queued.length} 项，跳过 {entry.details.skipped.length} 项</summary>
        {entry.details.scope.trace_id && <div>追踪 ID：<code>{entry.details.scope.trace_id}</code></div>}
        {entry.details.queued.map(id => <div key={id}>已排队：<code>{id}</code></div>)}
        {entry.details.skipped.map(item => <div key={item.delivery_id}>已跳过：<code>{item.delivery_id}</code></div>)}
      </details>}
  </>;
}

/** 显示网关管理中的最近审计记录；读取失败时就地提示。 */
export function AuditTable() {
  const list = useRecordList<Audit>('admin/audit', { paged: false, live: false });
  return <>
    {list.error && <p role="alert">{list.error}</p>}
    <ListFeedback rows={list.rows} error={list.error} loading="正在加载操作记录…" empty="暂无操作记录" />
    {!!list.rows?.length && <div className="log-table table-scroll" role="region" aria-label="操作记录表" tabIndex={0}>
      <table className="audit-table">
        <thead><tr><th scope="col" className="log-time">时间</th><th scope="col" className="audit-actor">账号</th>
          <th scope="col">操作</th><th scope="col" className="log-status">结果</th></tr></thead>
        <tbody>{list.rows.map(entry => <tr key={entry.id}>
          <td className="log-time"><time dateTime={entry.time}>{new Date(entry.time).toLocaleString('zh-CN', { hour12: false })}</time></td>
          <td><Highlight text={entry.actor} keyword={list.keyword} /></td>
          <td><AuditSummary entry={entry} keyword={list.keyword} /></td>
          <td><Badge tone={entry.success === true ? 'success' : entry.success === false ? 'danger' : 'neutral'}>
            {entry.success === true ? '成功' : entry.success === false ? '失败' : '***'}</Badge></td>
        </tr>)}</tbody>
      </table>
    </div>}
  </>;
}
