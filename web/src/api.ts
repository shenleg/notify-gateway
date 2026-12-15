// 同源管理 API；未授权时销毁后台页面，不在浏览器存储凭据。
export type Session = { initialized: boolean; username: string | null };
export type Audit = { id: number; time: string; action: string; actor: string; success: boolean;
  details?: { scope: { trace_id?: string }; queued: string[];
    skipped: { delivery_id: string; reason: string }[] } | { scope: string; key: string; cancelled: number } };

/** 请求 path 对应的管理资源；按 method 发送可选 JSON，返回解析结果，失败抛出可展示的错误。 */
export async function api<T>(path: string, method = 'GET', body?: object): Promise<T> {
  const response = await fetch('/api/' + path, {
    method,
    headers: body ? { 'Content-Type': 'application/json' } : {},
    body: JSON.stringify(body),
  });
  if (response.status === 401 && path.startsWith('admin/')) location.reload();
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw new Error(error.detail || '操作失败，请稍后再试');
  }
  return response.json();
}
