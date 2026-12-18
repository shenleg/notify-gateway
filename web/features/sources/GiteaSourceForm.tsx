// Gitea 实例的创建和编辑表单，密钥仅在提交时读取。
import { useState } from 'react';
import { Button } from '../../shared/ui/controls';

type Props = {
  initialName?: string; busy: boolean;
  save: (values: { name: string; secret?: string }) => Promise<void>;
};

/** 用 initialName 区分编辑和新建；编辑时不回填密钥，save 失败会保留输入并显示错误。 */
export function GiteaSourceForm({ initialName, busy, save }: Props) {
  const [error, setError] = useState('');
  const editing = initialName !== undefined;
  return <form onSubmit={async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    setError('');
    try {
      await save({ name: String(data.get('name')), secret: String(data.get('secret')) || undefined });
      if (!editing) form.reset();
    } catch (err) { setError((err as Error).message); }
  }}>
    <label>实例名称<input name="name" defaultValue={initialName} required maxLength={64} /></label>
    <label>Webhook 密钥<input name="secret" required={!editing} type="password" maxLength={512}
      autoComplete="new-password" placeholder={editing ? '留空保留原密钥' : undefined} /></label>
    <Button busy={busy}>{editing ? '保存事件源' : '添加事件源'}</Button>
    {error && <span role="alert">{error}</span>}
  </form>;
}
