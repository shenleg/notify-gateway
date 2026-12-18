// 实例列表共用的删除确认与错误提示；删除请求由调用方提供。
import { useState } from 'react';
import { Button } from './controls';
import { ConfirmDialog } from './overlays';

/** 为指定 name 和 kind 提供删除确认；onDelete 成功后刷新调用方，失败则在弹窗内显示原因。 */
export function InstanceDeleteButton({ kind, name, disabled, onDelete }: {
  kind: '事件源' | '投递渠道'; name: string; disabled: boolean; onDelete: () => Promise<void>;
}) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  async function confirm() {
    setBusy(true);
    setError('');
    try {
      await onDelete();
      setOpen(false);
    } catch (err) { setError((err as Error).message); }
    finally { setBusy(false); }
  }

  return <>
    <Button type="button" variant="ghost" aria-label={`删除${kind}：${name}`} disabled={disabled}
      onClick={() => { setError(''); setOpen(true); }}>删除</Button>
    <ConfirmDialog open={open} title={`删除${kind}？`} confirm="确认删除" busy={busy}
      onClose={() => setOpen(false)} onConfirm={() => void confirm()}>
      <p>将删除「{name}」及其在网关中保存的凭据，历史记录会保留。</p>
      {error && <div role="alert" className="whitespace-pre-line">{error}</div>}
    </ConfirmDialog>
  </>;
}
