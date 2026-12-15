// 在规则模拟和模板预览中提供独立、初始为空的测试目标选择。
import { useState } from 'react';
import { api } from '../../shared/api/api';
import { Button } from '../../shared/ui/controls';

type Instance = { id: string; name: string; type: string; enabled: boolean; url?: string };
type Result = { status: string; detail: string };

/** 让管理员从 instances 显式选择目标，再向 path 提交内容 payload；失败原地显示，不抛出请求错误。 */
export function TestSend({ instances, path, payload }: { instances: Instance[]; path: string; payload: object }) {
  const [target, setTarget] = useState('');
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<Result>();
  const targets = instances.filter(item => item.enabled && item.type === 'webhook');
  return <form className="preview-test" onSubmit={async event => {
    event.preventDefault();
    if (!target || busy) return;
    setBusy(true);
    setResult(undefined);
    try { setResult(await api<Result>(path, 'POST', { ...payload, target_channel_id: target })); }
    catch (err) { setResult({ status: 'failed', detail: (err as Error).message }); }
    finally { setBusy(false); }
  }}>
    <label>测试目标<select value={target} disabled={busy} onChange={e => {
      setTarget(e.target.value);
      setResult(undefined);
    }}>
      <option value="">请选择测试目标</option>
      {targets.map(item => <option key={item.id} value={item.id}>{item.name} · {item.url}</option>)}
    </select></label>
    <Button busy={busy} disabled={!target}>测试发送</Button>
    {result && (result.status === 'success'
      ? <p className="success" role="status">测试发送成功</p>
      : <p role="alert">测试发送未成功：{result.detail}</p>)}
  </form>;
}
