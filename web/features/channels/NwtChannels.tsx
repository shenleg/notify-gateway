// 管理受信 nwtweb 实例及明确指定的测试目标，显示脱敏的连接与传输证据。
import { Activity, MessageSquare, Pencil, Plus } from 'lucide-react';
import { CatalogRow, PanelHeading } from '../../shared/ui/workspace';
import { useEffect, useState } from 'react';
import { api } from '../../shared/api/api';
import { Badge, Button, Empty, Loading } from '../../shared/ui/controls';
import { InstanceDeleteButton } from '../../shared/ui/InstanceDeleteButton';

type Instance = { id: string; type: 'nwt'; name: string; url: string; enabled: boolean; auth: 'bearer' };
type Member = { submitted: boolean; transport_acknowledged: boolean; skipped: boolean; has_error: boolean };
type Check = {
  id: number; name: string; time: string; kind: 'health' | 'user' | 'group';
  result: {
    detail: string; http_status: number | null; online_contacts?: number | null;
    phase?: keyof typeof phaseLabel | null; submitted?: boolean | null;
    submission?: string; request_id?: string | null; recipients?: Member[];
  };
};
const endpoint = 'admin/channels/nwt';
const fresh: Instance = { id: '', type: 'nwt', name: '', url: '', enabled: false, auth: 'bearer' };
const kindLabel = { health: '连接检查', user: '单聊测试', group: '群聊测试' };
const phaseLabel = { offline: '离线', starting: '上线中', online: '在线', stopping: '下线中', failed: '故障' };
const submissionLabel: Record<string, string> = {
  none: '未提交', some: '部分提交', all: '已提交', unknown: '提交状态未知',
};
// 与公开 HTTP 契约的正文预算一致；服务端仍独立校验。
const maxBytes = 4096;

/** 呈现内网通配置、显式测试与最近检查；管理请求错误在本页显示，无参数。 */
export function NwtChannels() {
  const [instances, setInstances] = useState<Instance[]>([]);
  const [checks, setChecks] = useState<Check[]>([]);
  const [editing, setEditing] = useState<Instance>();
  const [instance, setInstance] = useState('');
  const [kind, setKind] = useState('');
  const [target, setTarget] = useState('');
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState('');
  const bytes = new TextEncoder().encode(text).length;

  async function run(task: () => Promise<void>) {
    setError('');
    setBusy(true);
    try { await task(); }
    catch (err) { setError((err as Error).message); }
    finally { setBusy(false); }
  }
  async function loadChecks() {
    setChecks(await api<Check[]>(`${endpoint}/checks`));
  }
  async function load() {
    const all = await api<Instance[]>('admin/channels');
    setInstances(all.filter(item => item.type === 'nwt'));
    await loadChecks();
  }
  useEffect(() => { void run(load); }, []);

  function edit(item?: Instance) {
    setError('');
    setInstance('');
    setKind('');
    setTarget('');
    setText('');
    setEditing(item);
  }

  return <section className="desk-panel channels nwt-channels">
    <PanelHeading title={editing ? (editing.id ? '编辑内网通' : '新增内网通') : '内网通'} icon={MessageSquare}
      actions={!editing && <Button disabled={busy} onClick={() => edit(fresh)}><Plus aria-hidden="true" />新增内网通</Button>} />
    {error && <p role="alert">{error}</p>}
    {editing ? <form onSubmit={event => {
      event.preventDefault();
      const data = new FormData(event.currentTarget);
      const { id, type, auth } = editing;
      void run(async () => {
        await api(id ? `${endpoint}/${id}` : endpoint, id ? 'PUT' : 'POST', {
          type, auth, name: String(data.get('name')).trim(), url: String(data.get('url')).trim(),
          enabled: data.has('enabled'), token: data.get('token') || undefined,
        });
        edit();
        await load();
      });
    }}>
      <label>渠道名称<input name="name" defaultValue={editing.name} required maxLength={64} /></label>
      <label>服务地址<input type="url" name="url" defaultValue={editing.url} required maxLength={2048}
        placeholder="https://nwt.example" /></label>
      <label>Bearer 令牌<input name="token" type="password" autoComplete="new-password" required={!editing.id}
        placeholder={editing.id ? '留空沿用原令牌，更换地址须重新填写' : ''} /></label>
      <label className="channel-enable"><input type="checkbox" name="enabled" defaultChecked={editing.enabled} />启用渠道</label>
      <div className="channel-actions">
        <Button busy={busy}>保存渠道</Button>
        <button type="button" className="plain" disabled={busy} onClick={() => edit()}>取消</button>
      </div>
    </form> : <>
      {busy && !instances.length && <Loading>正在读取内网通实例…</Loading>}
      {!busy && !error && !instances.length && <Empty>尚未配置内网通实例。</Empty>}
      <div className="catalog-list">{instances.map(item => <CatalogRow key={item.id} title={item.name} icon={MessageSquare}
        status={<Badge tone={item.enabled ? 'success' : 'neutral'}>{item.enabled ? '已启用' : '已停用'}</Badge>}
        description={<code>{item.url}</code>}
        actions={<>
          <Button variant="secondary" aria-label={`编辑${item.name}`} disabled={busy} onClick={() => edit(item)}><Pencil aria-hidden="true" />编辑</Button>
          <Button variant="ghost" disabled={busy} onClick={() => void run(async () => {
            await api(`${endpoint}/${item.id}/health`, 'POST');
            await loadChecks();
          })}><Activity aria-hidden="true" />检查连接</Button>
          <InstanceDeleteButton kind="投递渠道" name={item.name} disabled={busy} onDelete={async () => {
            await api(`admin/channels/${encodeURIComponent(item.id)}`, 'DELETE');
            if (instance === item.id) { setInstance(''); setTarget(''); }
            setInstances(current => current.filter(channel => channel.id !== item.id));
          }} />
        </>} />)}</div>
      {instances.some(item => item.enabled) && <form onSubmit={event => {
        event.preventDefault();
        if (busy || !instance || !kind || !target.trim() || !bytes || bytes > maxBytes) return;
        void run(async () => {
          // 每次公开 POST 都是新请求；旧目标不能由再次点击直接沿用。
          setTarget('');
          await api(`${endpoint}/${instance}/test`, 'POST', { kind, target_id: target, text });
          await loadChecks();
        });
      }}>
        <label>测试实例<select required value={instance} disabled={busy} onChange={event => {
          setInstance(event.target.value); setTarget('');
        }}><option value="">请选择已启用的实例</option>
          {instances.filter(item => item.enabled).map(item => <option value={item.id} key={item.id}>{item.name}</option>)}
        </select></label>
        <label>目标类型<select required value={kind} disabled={busy} onChange={event => {
          setKind(event.target.value); setTarget('');
        }}><option value="">请选择目标类型</option><option value="user">单聊用户</option><option value="group">群聊</option>
        </select></label>
        <label>原始目标 ID<input required value={target} onChange={event => setTarget(event.target.value)}
          disabled={busy || !kind} autoComplete="off" /></label>
        <label>测试正文<textarea required value={text} onChange={event => setText(event.target.value)}
          disabled={busy} />{bytes} / {maxBytes} UTF-8 字节</label>
        <div className="channel-actions"><Button busy={busy} disabled={!instance || !kind || !target.trim() || !bytes || bytes > maxBytes}>
          发送测试消息
        </Button></div>
      </form>}
      {checks.length > 0 && <div aria-live="polite" className="panel-inset">
        <h3>检查记录</h3>
        {checks.map(({ id, name, time, kind, result }) => <div className="channel-row" key={id}>
          <div>{name} · {kindLabel[kind]} · #{id}<div>{new Date(time).toLocaleString('zh-CN')}</div></div>
          <div>{result.detail}{result.http_status && ` · HTTP ${result.http_status}`}
            {result.phase && <div>后台阶段：{phaseLabel[result.phase]}</div>}
            {result.online_contacts != null && <div>{result.online_contacts} 名在线联系人</div>}
            {result.submission && <div>{result.submission === 'unknown' && result.submitted === true
              ? '至少一路已提交，范围未知' : submissionLabel[result.submission]}</div>}
            {!!result.recipients?.length && <details><summary>{result.recipients.length} 名成员：
              {result.recipients.filter(member => member.submitted).length} 提交、
              {result.recipients.filter(member => member.transport_acknowledged).length} 传输确认、
              {result.recipients.filter(member => member.skipped).length} 跳过</summary>
              <ol>{result.recipients.map((member, index) => <li key={index}>{member.skipped ? '跳过'
                : member.transport_acknowledged ? '传输已确认' : member.submitted ? '已提交，未确认' : '未提交'}
                {member.has_error && ' · 上游报告异常'}</li>)}</ol></details>}
            {result.request_id && <div>上游请求 ID：{result.request_id}</div>}
          </div>
        </div>)}
      </div>}
    </>}
  </section>;
}
