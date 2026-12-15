// 事件与投递记录共用的精确组合筛选表单和状态文案。
import { useState } from 'react';

export const deliveryStatus: Record<string, string> = {
  pending: '待发送', sending: '发送中', success: '发送成功', unknown: '结果未知',
  transport_acknowledged: '传输已确认（送达未验证）', partial: '群聊部分提交', rejected: '请求被拒绝',
  permanent: '永久失败', temporary: '暂时失败', connection_error: '连接失败', failed: '最终失败',
  cancelled: '已取消', canceled: '已取消', recovery_hold: '恢复后待核对',
};
export const eventOutcome: Record<string, string> = {
  pending: '待处理', matched: '已匹配', unmatched: '未匹配', filtered: '已过滤',
  channel_unavailable: '渠道不可用', closed: '已关闭通知', missing_mapping: '缺少映射', cancelled: '已取消',
  failed: '处理失败', recovery_hold: '恢复后待核对',
};
const fields = [
  ['source_type', '事件源类型'], ['source_id', '事件源实例 ID'], ['type', '事件类型'],
  ['repository', '仓库'], ['actor', '操作人'], ['rule_id', '规则 ID'], ['channel_id', '渠道实例 ID'],
  ['target', '通知目标'], ['trace_id', '追踪 ID'],
];

/** 渲染共用筛选表单；提交或清空时把查询串传给 onApply，渲染不发请求。 */
export function RecordFilters({ onApply }: { onApply: (query: string) => void }) {
  const [values, setValues] = useState<Record<string, string>>({});
  const update = (key: string, value: string) => setValues(previous => ({ ...previous, [key]: value }));
  return <form className="record-filters" onSubmit={event => {
    event.preventDefault();
    onApply(new URLSearchParams(Object.entries(values).map(([key, value]) => [key, value.trim()])
      .filter(([, value]) => value)).toString());
  }}>
    <div className="record-filter-fields">
      {fields.map(([key, label]) => <label key={key}>{label}
        <input value={values[key] ?? ''} onChange={event => update(key, event.target.value)} />
      </label>)}
      {([['event_outcome', '处理结果', eventOutcome], ['delivery_status', '投递状态', deliveryStatus]] as const)
        .map(([key, label, options]) => <label key={key}>{label}
          <select value={values[key] ?? ''} onChange={event => update(key, event.target.value)}>
            <option value="">全部</option>
            {Object.entries(options).filter(([value]) => value !== 'canceled').map(([value, name]) =>
              <option key={value} value={value}>{name}</option>)}
          </select>
        </label>)}
    </div>
    <div className="record-actions">
      <button>筛选</button>
      <button type="button" className="plain" onClick={() => { setValues({}); onApply(''); }}>清空筛选</button>
    </div>
  </form>;
}
