// 从消息模板库选择生命周期示例，填入尚未保存的通用路由规则。
type Template = { id: string; name: string; event_type?: string; target_field?: string };
type Example = Template & { event_type: string };

/** 返回示例选择器；templates 提供可选示例，add 将选中的示例填入规则草稿，不发请求。 */
export function GiteaExamples({ templates, add }: { templates: Template[]; add: (item: Example) => void }) {
  return <label>PR 与 Issue 示例<select value="" onChange={event => {
    const item = templates.find(template => template.id === event.target.value);
    if (item?.event_type) add({ ...item, event_type: item.event_type });
  }}>
    <option value="">请选择示例</option>
    {templates.filter(item => item.event_type).map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
  </select></label>;
}
