// 管理独立 Gitea 实例；密钥只从当前表单提交，不保存在组件状态中。
import { useEffect, useState } from 'react';
import { api } from './api';

type Source = { id: string; type: string; name: string; enabled: boolean };

/** 展示实例、接入说明和配置表单；无需参数，返回管理区域，请求错误就地提示。 */
export function Sources() {
  const [items, setItems] = useState<Source[]>([]);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [rotated, setRotated] = useState('');

  async function run(task?: () => Promise<void>) {
    setBusy(true);
    setError('');
    setRotated('');
    try {
      await task?.();
      setItems(await api<Source[]>('admin/sources'));
    } catch (err) { setError((err as Error).message); }
    finally { setBusy(false); }
  }
  useEffect(() => { void run(); }, []);

  return <section className="sources">
    <h2>Gitea 事件源</h2>
    <form onSubmit={event => {
      event.preventDefault();
      const form = event.currentTarget;
      const fields = Object.fromEntries(new FormData(form));
      void run(async () => {
        await api('admin/sources', 'POST', { type: 'gitea', ...fields });
        form.reset();
      });
    }}>
      <label>实例名称<input name="name" required maxLength={64} /></label>
      <label>Webhook 密钥<input name="secret" required type="password" maxLength={512} autoComplete="new-password" /></label>
      <button disabled={busy}>添加事件源</button>
    </form>
    {error && <p role="alert">{error}</p>}
    {items.map(source => {
      const path = `admin/sources/${source.id}`;
      return <article key={source.id} aria-label={source.name}>
        <div className="source-heading">
          <h3>{source.name}</h3>
          <span className={source.enabled ? 'success' : ''}>{source.enabled ? '已启用' : '已停用'}</span>
          <button className="plain" disabled={busy} onClick={() => run(async () => {
            await api(path, 'PATCH', { enabled: !source.enabled });
          })}>{source.enabled ? '停用' : '启用'}</button>
        </div>
        <code>{location.origin}/hooks/{source.id}</code>
        <p>在 Gitea 添加原生 Webhook，选择 POST、<code>application/json</code> 和 Push 事件，填写与此实例一致的密钥。</p>
        <details>
          <summary>更换密钥</summary>
          <form onSubmit={event => {
            event.preventDefault();
            const form = event.currentTarget;
            const secret = new FormData(form).get('secret');
            void run(async () => {
              await api(path, 'PATCH', { secret });
              form.reset();
              setRotated(source.id);
            });
          }}>
            <label>新密钥<input name="secret" required type="password" maxLength={512} autoComplete="new-password" /></label>
            <button disabled={busy}>保存密钥</button>
          </form>
          {rotated === source.id && <span role="status" className="success">密钥已更换</span>}
        </details>
      </article>;
    })}
  </section>;
}
