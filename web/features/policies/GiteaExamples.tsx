// 从消息模板库选择示例，填入尚未保存的通用路由规则。
import type { RuleTemplate } from './ruleTypes';

type Example = RuleTemplate & { event_type: string };

/** 按模板库顺序展示模板示例；add 将选中的示例填入规则草稿，不发请求。 */
export function RuleExamples({ templates, add, disabled }: {
  templates: RuleTemplate[]; add: (item: Example) => void; disabled: boolean;
}) {
  return <details className="route-help">
    <summary>从示例创建</summary>
    <label>选择规则示例<select value="" disabled={disabled} onChange={event => {
      const item = templates.find(template => template.id === event.target.value);
      if (item?.event_type) add({ ...item, event_type: item.event_type });
    }}>
      <option value="">请选择示例</option>
      {templates.filter(item => item.event_type).map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
    </select></label>
  </details>;
}
