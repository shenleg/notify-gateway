// 来源和渠道共用的声明式文本表单，敏感项只从提交瞬间的 DOM 读取。
import { useState } from 'react';
import { Button } from '../ui/controls';

type Setting = { label: string; sensitive: boolean; required: boolean };
export type Manifest = {
  id: string; name: string; version: string; api_version: number;
  settings: Record<string, Setting>; example: Record<string, unknown>;
};
type Values = Record<string, string>;
type Props = {
  manifest: Manifest; initial?: Values; submit: string; busy: boolean;
  save: (name: string, settings: Values) => Promise<void>;
};

/** 按 manifest 生成实例表单；有 initial 时编辑。按钮由 submit 和 busy 控制，save 失败时保留输入并就地提示。 */
export function AdapterForm({ manifest, initial, submit, busy, save }: Props) {
  const [error, setError] = useState('');
  const [saved, setSaved] = useState(false);
  return <form className="adapter-form" onInput={() => setSaved(false)} onSubmit={async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const settings = readAdapterSettings(data, manifest);
    setError('');
    setSaved(false);
    try {
      await save(String(data.get('name') || ''), settings);
      form.reset();
      setSaved(true);
    } catch (err) { setError((err as Error).message); }
  }}>
    {!initial && <label>实例名称<input name="name" required maxLength={64} /></label>}
    <AdapterFields manifest={manifest} initial={initial} />
    <Button busy={busy}>{submit}</Button>
    {error && <span role="alert">{error}</span>}
    {initial && saved && <span role="status" className="success">设置已保存</span>}
  </form>;
}

/** 只从已提交的 data 读取 manifest 声明的非空设置；缺少项留给后端校验。 */
export function readAdapterSettings(data: FormData, manifest: Manifest): Values {
    // 清单字段与实例名称分区，允许扩展本身声明 name 等同名设置项。
    return Object.fromEntries(Object.keys(manifest.settings).flatMap(key => {
      const value = data.get(`setting.${key}`);
      return typeof value === 'string' && value !== '' ? [[key, value]] : [];
    }));
}

/** 根据 manifest 和 initial 渲染设置字段；编辑时不回填凭据。 */
export function AdapterFields({ manifest, initial, secretHint = '留空保留原凭据' }: {
  manifest: Manifest; initial?: Values; secretHint?: string;
}) {
  return <>
    {Object.entries(manifest.settings).map(([key, field]) => <label key={key}>
      <span>{field.label}{field.sensitive && <small> · 敏感</small>}{!field.required && <small> · 可选</small>}</span>
      <input type={field.sensitive ? 'password' : 'text'} name={`setting.${key}`}
        required={field.required && !(initial && field.sensitive)}
        autoComplete={field.sensitive ? 'new-password' : 'off'}
        defaultValue={field.sensitive ? '' : initial?.[key]}
        placeholder={field.sensitive && initial ? secretHint : undefined} />
    </label>)}
  </>;
}
