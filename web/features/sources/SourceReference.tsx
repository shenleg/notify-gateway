// 展示事件源的支持事件、规则可用字段、模板变量和规范化事件示例。
type Fields = Record<string, string>;
type Reference = {
  events: Fields;
  rule_fields: Fields;
  template_variables: Fields;
  example: Record<string, unknown>;
};

function Descriptions({ title, fields }: { title: string; fields: Fields }) {
  return <div><strong>{title}</strong>
    {Object.entries(fields).map(([key, description]) => <div key={key}><code>{key}</code> · {description}</div>)}
  </div>;
}

/** 展示 reference 提供的字段与规范化事件，初始折叠；展开不读取实例配置。 */
export function SourceReference({ reference }: { reference: Reference }) {
  return <details>
    <summary>字段与示例</summary>
    <Descriptions title="支持事件" fields={reference.events} />
    <Descriptions title="规则字段" fields={reference.rule_fields} />
    <Descriptions title="模板变量" fields={reference.template_variables} />
    <pre>{JSON.stringify(reference.example, null, 2)}</pre>
  </details>;
}
