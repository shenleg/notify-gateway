// 在规则模拟和模板预览中提供独立、初始为空的测试目标选择。
import { useState } from 'react';
import { Button } from '../../shared/ui/controls';
import type { Instance } from './ruleTypes';

type Result = { status: string; detail: string };

/** 渲染 instances 中可用的测试目标，显式选择后调用 send 并显示结果；发送失败原地显示。 */
export function TestSend({ instances, send }: { instances: Instance[]; send: (target: string) => Promise<Result> }) {
  const [target, setTarget] = useState('');
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<Result>();
  const targets = instances.filter(item => item.enabled && item.type === 'webhook');
  return <form className="preview-test" onSubmit={async event => {
    event.preventDefault();
    if (!target || busy) return;
    setBusy(true);
    setResult(undefined);
    try { setResult(await send(target)); }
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
