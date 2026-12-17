// 日志查询入口：分类切换和脱敏、留存设置。
import { Activity, Network, Shield } from 'lucide-react';
import { useState } from 'react';
import { AccessLogs, AuditLogs, SystemLogs } from './LogLists';
import { RetentionSettings, SensitiveFields } from './LogSettings';

// 保持网关管理页使用原有的只读审计表。
export { AuditTable } from './AuditTable';

const categories = [
  { label: '系统日志', Icon: Activity, View: SystemLogs },
  { label: '操作日志', Icon: Shield, View: AuditLogs },
  { label: '访问日志', Icon: Network, View: AccessLogs },
];

/** 返回分类日志及留存设置；无需参数，读取失败时就地提示，系统日志自动重试。 */
export function Logs() {
  const [category, setCategory] = useState(categories[0]);
  const [revision, setRevision] = useState(0);
  return <>
    <div className="record-page logs">
      <div className="record-tabs" role="group" aria-label="日志分类">{categories.map(item => <button key={item.label}
        type="button" className="plain" aria-pressed={category === item} onClick={() => setCategory(item)}>
        <item.Icon aria-hidden="true" />{item.label}</button>)}</div>
      <category.View key={revision} />
    </div>
    <SensitiveFields onSaved={() => setRevision(current => current + 1)} />
    <RetentionSettings onSaved={() => setRevision(current => current + 1)} />
  </>;
}
