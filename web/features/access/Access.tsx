// 处理首次接管与管理员登录，不持久化表单输入。
import { useState } from 'react';
import { api } from '../../shared/api/api';
import { Button } from '../../shared/ui/controls';

/** 呈现登录或首次接管表单；成功后用 done 交接账号，失败就地提示。 */
export function Access({ setup, done }: { setup: boolean; done: (username: string) => void }) {
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [created, setCreated] = useState('');

  if (created) return <>
    <h1>管理员已创建</h1>
    <p>目前没有事件源和投递渠道。可以先进入后台，稍后再接入。</p>
    <button onClick={() => done(created)}>跳过事件源与投递渠道设置</button>
  </>;

  return <>
    <h1>{setup ? '创建管理员' : '管理员登录'}</h1>
    {setup && <p>请从宿主机 <code>credentials/bootstrap</code> 文件中读取一次性初始化凭据。</p>}
    <form onSubmit={async event => {
      event.preventDefault();
      const { username, password, token, confirm } = Object.fromEntries(new FormData(event.currentTarget));
      if (setup && password !== confirm) return setError('两次输入的密码不一致');
      setBusy(true);
      setError('');
      let claimed = false;
      try {
        if (setup) {
          await api('setup', 'POST', { username, password, token });
          claimed = true;
        }
        const account = await api<{ username: string }>('login', 'POST', { username, password });
        if (setup) setCreated(account.username);
        else done(account.username);
      } catch (err) {
        if (claimed) location.reload(); // 接管已经提交，不能要求用户再次提交同一个凭据。
        else setError((err as Error).message);
      } finally {
        setBusy(false);
      }
    }}>
      {setup && <label>初始化凭据<input name="token" type="password" required autoComplete="off" /></label>}
      <label>管理员账号<input name="username" required maxLength={64} autoComplete="username" placeholder="字母、数字、点、横线或下划线" /></label>
      <label>密码<input name="password" type="password" minLength={12} maxLength={256} required
        placeholder={setup ? '至少 12 个字符' : ''} autoComplete={setup ? 'new-password' : 'current-password'} /></label>
      {setup && <label>确认密码<input name="confirm" type="password" required autoComplete="new-password" /></label>}
      {error && <span role="alert">{error}</span>}
      <Button busy={busy}>{setup ? '创建管理员' : '登录'}</Button>
    </form>
  </>;
}
