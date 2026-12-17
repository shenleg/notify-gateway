// 管理生效的普通配置；历史只读，保存和回滚都带上管理员看到的版本号。
import { Download, FileCode2, History, RefreshCw } from 'lucide-react';
import { PanelHeading } from '../../shared/ui/workspace';
import { useEffect, useState } from 'react';
import { api } from '../../shared/api/api';
import { Button, Loading } from '../../shared/ui/controls';
import { ConfirmDialog } from '../../shared/ui/overlays';

type Version = { version: number; time: string };
type Snapshot = Version & { yaml: string; error?: string };
const root = 'admin/config';

/** 返回 YAML 编辑和回滚界面；加载有效版本后用 onSave 同步网关名称，请求错误就地展示。 */
export function Config({ onSave }: { onSave: (name: string) => void }) {
  const [current, setCurrent] = useState<Snapshot>();
  const [versions, setVersions] = useState<Version[]>([]);
  const [preview, setPreview] = useState<Snapshot>();
  const [draft, setDraft] = useState('');
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError('');
    setNotice('');
    setConfirm(false);
    try { await action(); }
    catch (err) { setError((err as Error).message); }
    finally { setBusy(false); }
  }

  async function load(action: 'refresh' | 'save' | 'rollback') {
    const version = current?.version;
    const snapshot = action === 'save' ? await api<Snapshot>(root, 'PUT', { version, yaml: draft })
      : action === 'rollback' ? await api<Snapshot>(`${root}/versions/${preview!.version}/rollback`, 'POST', { version })
      : await api<Snapshot>(root);
    setCurrent(snapshot);
    setDraft(snapshot.yaml);
    setPreview(undefined);
    if (action !== 'refresh') setNotice(`${action === 'save' ? '已保存' : '已回滚'}，版本 ${snapshot.version} 已生效`);
    onSave((await api<{ gateway_name: string }>('admin/settings')).gateway_name);
    setVersions(await api<Version[]>(`${root}/versions`));
  }
  useEffect(() => { void run(() => load('refresh')); }, []);

  return <div className="config workspace-split">
    <section className="desk-panel">
      <PanelHeading title="生效配置" icon={FileCode2} description={current && `生效版本 ${current.version}`}
        actions={<>
          <Button variant="secondary" disabled={busy} onClick={() => run(() => load('refresh'))}><RefreshCw aria-hidden="true" />刷新配置</Button>
          <a className="workspace-link" href="/api/admin/config/export" download><Download aria-hidden="true" />导出 YAML</a>
        </>} />
      {current?.error && <p role="alert">宿主机修改未生效：{current.error}</p>}
      {busy && !notice && <Loading>{current ? '正在处理配置…' : '正在读取配置…'}</Loading>}
      <label>高级 YAML 编辑器
        <textarea className="workspace-code" spellCheck={false} disabled={busy || !current} value={draft} onChange={event => {
          setDraft(event.target.value);
          setError('');
          setNotice('');
          setConfirm(false);
        }} />
      </label>
      <p><code>config/gateway.yaml</code> · 凭据请在实例表单中更换。</p>
      {error && <p role="alert">{error}</p>}
      {notice && <p role="status" className="success">{notice}</p>}
      <Button disabled={busy || !current || (!current.error && draft === current.yaml)}
        onClick={() => run(() => load('save'))}>保存配置</Button>
    </section>
    <section className="desk-panel">
      <PanelHeading title="版本历史" icon={History} />
      <label>历史版本
        <select disabled={busy} value={preview?.version ?? ''} onChange={event => {
          const selected = event.target.value;
          void run(async () => setPreview(selected ? await api<Snapshot>(`${root}/versions/${selected}`) : undefined));
        }}>
          <option value="">选择版本查看配置</option>
          {versions.filter(item => item.version !== current?.version).map(item =>
            <option key={item.version} value={item.version}>版本 {item.version} · {new Date(item.time).toLocaleString('zh-CN')}</option>)}
        </select>
      </label>
      {preview && <>
        <textarea className="workspace-code" aria-label="历史配置" spellCheck={false} readOnly value={preview.yaml} />
        <Button variant="secondary" disabled={busy} onClick={() => setConfirm(true)}>回滚到此版本</Button>
        <ConfirmDialog open={confirm} title="回滚配置？" confirm="确认回滚"
          onClose={() => setConfirm(false)} onConfirm={() => void run(() => load('rollback'))}>
          将用版本 {preview.version} 覆盖当前文件和草稿，凭据保持不变。
        </ConfirmDialog>
      </>}
    </section>
  </div>;
}
