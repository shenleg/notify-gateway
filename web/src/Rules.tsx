// 编辑默认关闭的主分支推送规则，不为管理员代选事件源或出站实例。
import { useEffect, useState } from 'react';
import { api } from './api';

type Instance = { id: string; name: string; type: string; enabled: boolean };
type Rule = { template_id?: string; enabled: boolean; source_id: string; repository: string; branch: string; channel_id: string };

/** 返回推送规则表单，无需参数；加载或保存失败在页面显示错误。 */
export function Rules() {
  const [sources, setSources] = useState<Instance[]>([]);
  const [channels, setChannels] = useState<(Instance & { url: string })[]>([]);
  const [templates, setTemplates] = useState<{ id: string; name: string }[]>([]);
  const [rule, setRule] = useState<Rule>();
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => {
    Promise.all([api<Instance[]>('admin/sources'), api<(Instance & { url: string })[]>('admin/channels'),
      api<Rule>('admin/rules/push'), api<typeof templates>('admin/templates')]).then(([sources, channels, rule, items]) => {
      setTemplates(items);
      setSources(sources.filter(s => s.type === 'gitea'));
      setChannels(channels.filter(c => c.type === 'webhook'));
      setRule(rule);
    }).catch(err => setError(err.message));
  }, []);
  return <section className="rules">
    <h2>主分支推送</h2>
    {rule && <form onChange={() => { setSaved(false); setError(''); }} onSubmit={async event => {
      event.preventDefault();
      setBusy(true);
      setError('');
      try {
        setRule(await api<Rule>('admin/rules/push', 'PUT', rule));
        setSaved(true);
      } catch (err) { setError((err as Error).message); }
      finally { setBusy(false); }
    }}>
      <label>事件源实例<select required={rule.enabled} value={rule.source_id} disabled={busy}
        onChange={e => setRule({ ...rule, source_id: e.target.value })}>
        <option value="">请选择 Gitea 事件源</option>
        {sources.map(s => <option key={s.id} value={s.id}>{s.name}{!s.enabled && '（已停用）'}</option>)}
      </select></label>
      <label>仓库全名<input required={rule.enabled} value={rule.repository} disabled={busy} placeholder="组织名/仓库名"
        onChange={e => setRule({ ...rule, repository: e.target.value })} /></label>
      <label>分支名称<input required={rule.enabled} value={rule.branch} disabled={busy} placeholder="main"
        onChange={e => setRule({ ...rule, branch: e.target.value })} /></label>
      <label>出站实例<select required={rule.enabled} value={rule.channel_id} disabled={busy}
        onChange={e => setRule({ ...rule, channel_id: e.target.value })}>
        <option value="">请选择 Webhook 实例</option>
        {channels.map(c => <option key={c.id} value={c.id}>{c.name}{!c.enabled && '（已停用）'} · {c.url}</option>)}
      </select></label>
      <label>消息模板<select value={rule.template_id || ''} disabled={busy}
        onChange={e => setRule({ ...rule, template_id: e.target.value })}>
        <option value="">自动选择</option>
        {templates.map(t => <option key={t.id} value={t.id}>{t.name}</option>)}
      </select></label>
      <label className="rule-enable"><input type="checkbox" checked={rule.enabled} disabled={busy}
        onChange={e => setRule({ ...rule, enabled: e.target.checked })} />启用规则</label>
      <button disabled={busy}>保存规则</button>
    </form>}
    {saved && <p role="status" className="success">规则已保存</p>}
    {error && <p role="alert">{error}</p>}
  </section>;
}
