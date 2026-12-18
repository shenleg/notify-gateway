// 在渠道表单与管理接口之间转换通用出站 Webhook 的协议设置。
export type Protocol = {
  method?: 'POST' | 'PUT' | 'PATCH'; body_format?: 'json' | 'form' | 'text';
  headers?: Record<string, string>; body_template?: string; timeout_seconds?: number;
  signature_header?: string; success?: { field: string; value: string | boolean | number | null };
};

/** 读取提交的出站协议字段；无效 JSON 或不完整的成功条件会抛出可展示的错误。 */
export function readProtocol(data: FormData): Protocol {
  const headers = String(data.get('headers')).trim();
  const field = String(data.get('success_field')).trim();
  const expected = String(data.get('success_value')).trim();
  let parsedHeaders;
  let value;
  try { parsedHeaders = headers ? JSON.parse(headers) : undefined; }
  catch { throw new Error('普通请求头须填写 JSON 对象'); }
  if (field || expected) {
    if (!field || !expected) throw new Error('成功字段路径和成功值须同时填写');
    try { value = JSON.parse(expected); }
    catch { throw new Error('成功值须填写有效的 JSON 标量'); }
  }
  const body = String(data.get('body_template'));
  return {
    method: data.get('method') as Protocol['method'], body_format: data.get('body_format') as Protocol['body_format'],
    timeout_seconds: Number(data.get('timeout_seconds')), headers: parsedHeaders,
    body_template: body || undefined, signature_header: String(data.get('signature_header')).trim() || undefined,
    success: field ? { field, value } : undefined,
  };
}
