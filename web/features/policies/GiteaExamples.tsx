// 从消息模板库选择示例，填入尚未保存的通用路由规则。
import type { RuleTemplate } from './ruleTypes';

type Example = RuleTemplate & { event_type: string };

/** 按 sourceType 展示适用的模板示例；add 填入规则草稿，不发请求。 */
export function RuleExamples({ templates, sourceType, add, disabled }: {
  templates: RuleTemplate[]; sourceType: string; add: (item: Example) => void; disabled: boolean;
}) {
  const scoped = templates.filter(item => item.event_type && item.source_type === sourceType);
  // 没有专属示例的来源保留原有未限定来源的示例，避免影响已有使用方式。
  const examples = scoped.length ? scoped : templates.filter(item => item.event_type && !item.source_type);
  return <details className="route-help">
    <summary>从示例创建</summary>
    <label>选择规则示例<select value="" disabled={disabled} onChange={event => {
      const item = examples.find(template => template.id === event.target.value);
      if (item?.event_type) add({ ...item, event_type: item.event_type });
    }}>
      <option value="">请选择示例</option>
      {examples.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
    </select></label>
  </details>;
}
