// 通用入站表单：路径和类型映射与 YAML 同构，认证凭据只在提交时从表单读取。
import { useState } from 'react';
import { Button } from '../../shared/ui/controls';

export type Mapping = {
  event_id: string; actor: string; occurred_at: string; type_path: string;
  types: Record<string, string>; fields: Record<string, object>;
};
const example: Mapping = {
  event_id: 'change_id', actor: 'operator', occurred_at: 'occurred_at', type_path: 'action',
  types: { failed: 'build.failed' },
  fields: { 'build.id': { path: 'build.id' }, 'build.name': { path: 'build.name' },
    'build.owner': { path: 'build.owner' } },
};

type Props = {
  initial?: Mapping; auth?: string; busy: boolean;
  save: (values: object) => Promise<void>;
};

/** 生成入站创建或编辑表单。initial、auth 为原配置，busy 时禁用提交；解析或 save 失败就地提示。 */
export function InboundForm({ initial, auth, busy, save }: Props) {
  const [error, setError] = useState('');
  const [saved, setSaved] = useState(false);
  const mapping = initial ?? example;
  return <form className="adapter-form inbound" onInput={() => setSaved(false)} onSubmit={async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const { name, auth, secret, types, fields, ...paths } = Object.fromEntries(new FormData(form));
    setError('');
    setSaved(false);
    try {
      await save({ ...(!initial && { name, type: 'webhook' }), settings: { auth, ...(secret && { secret }) },
        mapping: { ...paths, types: JSON.parse(String(types)), fields: JSON.parse(String(fields)) } });
      const credential = form.elements.namedItem('secret');
      if (credential instanceof HTMLInputElement) credential.value = '';
      if (!initial) form.reset();
      setSaved(true);
    } catch (err) {
      setError(err instanceof SyntaxError ? '请检查类型和业务字段映射的 JSON 格式' : (err as Error).message);
    }
  }}>
    {!initial && <label>来源名称<input name="name" required maxLength={64} /></label>}
    <label>认证方式<select name="auth" defaultValue={auth ?? 'bearer'}>
      <option value="bearer">Bearer 令牌</option><option value="hmac-sha256">HMAC-SHA256</option>
    </select></label>
    <label>认证凭据<input name="secret" type="password" required={!initial} autoComplete="new-password"
      placeholder={initial ? '留空保留原凭据' : undefined} /></label>
    <p>使用 POST 发送 JSON。令牌放在 <code>Authorization: Bearer &lt;令牌&gt;</code>；使用 HMAC-SHA256 时，以凭据为密钥对原始请求体签名，将小写十六进制签名放在 <code>X-Webhook-Signature</code> 请求头。</p>
    <label>业务标识路径<input name="event_id" required defaultValue={mapping.event_id} /></label>
    <label>操作人路径<input name="actor" required defaultValue={mapping.actor} /></label>
    <label>发生时间路径（ISO 8601）<input name="occurred_at" required defaultValue={mapping.occurred_at} /></label>
    <label>事件类型路径<input name="type_path" required defaultValue={mapping.type_path} /></label>
    <label className="wide">类型映射（JSON）<textarea name="types" required rows={3}
      defaultValue={JSON.stringify(mapping.types, null, 2)} /></label>
    <label className="wide">业务字段映射（JSON）<textarea name="fields" required rows={10}
      defaultValue={JSON.stringify(mapping.fields, null, 2)} /></label>
    <p>路径用点分隔。业务标识须在重投时保持不变。字符串数组可直接映射，例如 <code>{'{"recipients":{"path":"to_users"}}'}</code>，用于动态人员投递。</p>
    <p>标量业务字段可在 path 旁添加 transform（trim、upper、lower、string），或使用 <code>{'{"constant":"qa"}'}</code>。</p>
    <Button busy={busy}>{initial ? '保存映射' : '创建入站实例'}</Button>
    {error && <span role="alert">{error}</span>}
    {saved && <span role="status" className="success">{initial ? '映射已保存' : '实例已创建，请按需启用'}</span>}
  </form>;
}
