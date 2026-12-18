// 在事件源编辑区按需显示已存的凭据，与写入新凭据的表单分开。
import { useRef, useState } from 'react';
import { Button } from '../../shared/ui/controls';

type Values = Record<string, string>;

function CredentialValue({ label, value }: { label: string; value: string }) {
  const input = useRef<HTMLTextAreaElement>(null);
  const [feedback, setFeedback] = useState('');

  async function copy() {
    try {
      if (navigator.clipboard) {
        await navigator.clipboard.writeText(value);
      } else {
        // 直连内网 HTTP 时在抽屉内选中原值，兼容没有 Clipboard API 的浏览器。
        input.current?.select();
        if (!document.execCommand('copy')) throw new Error();
      }
      setFeedback('已复制');
    } catch {
      input.current?.select();
      setFeedback('无法访问剪贴板，请手动复制选中的凭据');
    }
  }

  return <div className="grid gap-2">
    <label>{label}<textarea ref={input} readOnly rows={2} value={value} className="font-mono" /></label>
    <div className="flex flex-wrap items-center gap-2">
      <Button type="button" variant="secondary" onClick={() => void copy()}>复制{label}</Button>
      {feedback && <span role="status">{feedback}</span>}
    </div>
  </div>;
}

/** 显示按需读取当前凭据的入口；labels 提供字段名称，load 失败在本区提示，隐藏时丢弃原值。 */
export function SourceCredentials({ labels, load }: { labels: Values; load: () => Promise<Values> }) {
  const [values, setValues] = useState<Values>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  async function toggle() {
    if (values) {
      setValues(undefined);
      return;
    }
    setBusy(true);
    setError('');
    try { setValues(await load()); }
    catch (err) { setError((err as Error).message); }
    finally { setBusy(false); }
  }

  return <div role="group" aria-label="当前凭据" className="mb-4 grid gap-3 border-b border-line pb-4">
    <Button type="button" variant="secondary" className="justify-self-start" busy={busy}
      aria-expanded={values !== undefined} onClick={() => void toggle()}>
      {values ? '隐藏当前凭据' : '查看当前凭据'}
    </Button>
    {error && <span role="alert">{error}</span>}
    {values && (Object.keys(values).length === 0 ? <span role="status">尚未设置凭据</span> :
      Object.entries(labels).filter(([key]) => Object.hasOwn(values, key)).map(([key, label]) =>
        <CredentialValue key={key} label={label} value={values[key]} />))}
  </div>;
}
