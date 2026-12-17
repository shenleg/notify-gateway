// 五类记录共用的筛选、分页、自动刷新和脱敏证据控件。
import { ListFilter, Pause, Play, Search } from 'lucide-react';
import { useEffect, useId, useState } from 'react';
import { api } from '../../shared/api/api';
import { DownloadMenu } from '../../shared/ui/overlays';

export const deliveryStatus: Record<string, string> = {
  pending: '待发送', sending: '发送中', success: '发送成功', unknown: '结果未知',
  transport_acknowledged: '传输已确认（送达未验证）', partial: '群聊部分提交', rejected: '请求被拒绝',
  permanent: '永久失败', temporary: '暂时失败', connection_error: '连接失败', failed: '最终失败',
  cancelled: '已取消', canceled: '已取消', recovery_hold: '恢复后待核对',
};
export const eventOutcome: Record<string, string> = {
  pending: '待处理', matched: '已匹配', unmatched: '未匹配', filtered: '已过滤',
  channel_unavailable: '渠道不可用', closed: '已关闭通知', missing_mapping: '缺少映射', cancelled: '已取消',
  failed: '处理失败', recovery_hold: '恢复后待核对',
};
const fields = [
  ['source_type', '事件源类型'], ['source_id', '事件源实例 ID'], ['type', '事件类型'],
  ['repository', '仓库'], ['actor', '操作人'], ['rule_id', '规则 ID'], ['channel_id', '渠道实例 ID'],
  ['target', '通知目标'], ['trace_id', '追踪 ID'],
];

const exactFields = {
  business: fields,
  system: [['trace_id', '追踪 ID']],
  audit: [['actor', '操作人'], ['action', '操作']],
  access: [['trace_id', '追踪 ID'], ['method', '请求方法'], ['status', 'HTTP 状态']],
} satisfies Record<string, string[][]>;
type Kind = keyof typeof exactFields;
const statusOptions = {
  business: [['event_outcome', '处理结果', eventOutcome], ['delivery_status', '投递状态', deliveryStatus]],
  system: [['level', '级别', { INFO: 'INFO', ERROR: 'ERROR' }]],
  audit: [['success', '操作结果', { '1': '成功', '0': '失败' }]],
  access: [],
} as const;

/** 提供按 kind 变化的筛选项；提交时将已应用条件传给 onApply，不直接发请求。 */
export function RecordFilters({ onApply, kind = 'business' }: { onApply: (query: string) => void; kind?: Kind }) {
  const [values, setValues] = useState<Record<string, string>>({});
  const [advanced, setAdvanced] = useState(false);
  const advancedId = useId();
  const update = (key: string, value: string) => setValues(previous => ({ ...previous, [key]: value }));
  function apply(filters: Record<string, string>) {
    const params = new URLSearchParams();
    for (const [key, raw] of Object.entries(filters)) {
      if (!raw.trim()) continue;
      params.set(key, key === 'from' || key === 'to' ? new Date(raw).toISOString() : raw.trim());
    }
    onApply(params.toString());
  }
  function recent(hours: number) {
    const start = new Date(Date.now() - hours * 60 * 60 * 1000);
    // datetime-local 显示浏览器本地时间；请求统一转换为 UTC。
    const local = new Date(start.getTime() - start.getTimezoneOffset() * 60 * 1000).toISOString().slice(0, 16);
    const next = { ...values, from: local, to: '' };
    setValues(next);
    apply(next);
  }
  return <form className="record-filters" onSubmit={event => {
    event.preventDefault();
    apply(values);
  }}>
    <div className="record-query-bar">
      <label className="record-search"><span className="sr-only">关键词</span><Search aria-hidden="true" />
        <input type="search" placeholder="搜索关键词…" value={values.q ?? ''} onChange={event => update('q', event.target.value)} />
      </label>
      <button type="submit">筛选</button>
      <button type="button" data-variant="secondary" aria-expanded={advanced} aria-controls={advancedId}
        onClick={() => setAdvanced(!advanced)}><ListFilter aria-hidden="true" />更多筛选</button>
      <button type="button" className="plain" onClick={() => { setValues({}); onApply(''); }}>清空筛选</button>
      <div className="record-quick-range">
        <button type="button" className="plain" onClick={() => recent(1)}>最近 1 小时</button>
        <button type="button" className="plain" onClick={() => recent(24)}>最近 24 小时</button>
      </div>
    </div>
    <div id={advancedId} hidden={!advanced}>
      <div className="record-filter-fields">
        {[
          ['from', '开始时间', 'datetime-local'], ['to', '结束时间', 'datetime-local'],
          ...exactFields[kind].map(([key, label]) => [key, label, 'text']),
        ].map(([key, label, type]) => <label key={key}>{label}
          <input type={type} value={values[key] ?? ''} onChange={event => update(key, event.target.value)} />
        </label>)}
        {statusOptions[kind].map(([key, label, options]) => <label key={key}>{label}
          <select value={values[key] ?? ''} onChange={event => update(key, event.target.value)}>
            <option value="">全部</option>
            {Object.entries(options).filter(([value]) => value !== 'canceled').map(([value, name]) =>
              <option key={value} value={value}>{name}</option>)}
          </select>
        </label>)}
      </div>
    </div>
  </form>;
}

type List<T> = { items: T[]; has_more: boolean };
const pageSize = 25; // 一页能容纳既有实时排障窗口，不让详情 DOM 随历史增长。
const refreshInterval = 5000; // 普通记录无需像系统日志一样每秒轮询。

/** 读取 path 对应的脱敏列表；筛选后回到第一页，revision 可触发重读，读取错误通过 error 返回。 */
export function useRecordList<T>(path: string, { paged = true, live = true, interval = refreshInterval,
  fixedQuery = '', revision, keepRowsOnRefresh = false }: { paged?: boolean; live?: boolean; interval?: number;
    fixedQuery?: string; revision?: string | number; keepRowsOnRefresh?: boolean } = {}) {
  const [query, setQuery] = useState('');
  const [page, setPage] = useState(1);
  const [paused, setPaused] = useState(false);
  const [generation, setGeneration] = useState(0);
  const filters = fixedQuery || query;
  const params = new URLSearchParams(filters);
  if (paged) {
    params.set('page', String(page));
    params.set('page_size', String(pageSize));
  }
  const url = `${path}?${params}`;
  const [result, setResult] = useState<{ url: string; generation: number; data: List<T> }>();
  const [failure, setFailure] = useState<{ url: string; message: string }>();
  const current = result?.url === url && result.generation === generation ? result.data : undefined;
  useEffect(() => {
    let disposed = false;
    let timer: number;
    async function load() {
      try {
        const entries = await api<List<T> | T[]>(url);
        if (!disposed) {
          setResult({ url, generation, data: Array.isArray(entries) ? { items: entries, has_more: false } : entries });
          setFailure(undefined);
        }
      } catch (err) {
        if (!disposed) setFailure({ url, message: (err as Error).message });
      }
      // 串行轮询；翻页后暂停实时追赶，避免新记录推动历史页。
      if (!disposed && live && !paused && page === 1) timer = window.setTimeout(load, interval);
    }
    if (!paused || !current) void load();
    return () => { disposed = true; window.clearTimeout(timer); };
    // current 只用于暂停瞬间保留结果，不能因请求成功而重启轮询。
  }, [url, generation, revision, live, paused, page, interval]);
  const refresh = () => setGeneration(value => value + 1);
  return {
    // 同条件刷新保留已展开的详情；切换筛选或页码时不显示上一份结果。
    rows: keepRowsOnRefresh && result?.url === url ? result.data.items : current?.items,
    loading: !current && failure?.url !== url, hasMore: !!current?.has_more, error: failure?.url === url ? failure.message : '',
    keyword: params.get('q') ?? '', query: filters, path, page, setPage, paused, setPaused, refresh, generation,
    apply: (value: string) => { setQuery(value); setPage(1); refresh(); },
  };
}

type Controls = Pick<ReturnType<typeof useRecordList>, 'path' | 'query' | 'page' | 'setPage' | 'hasMore' | 'paused' | 'setPaused'>;

/** 显示 list 的分页、刷新开关和完整筛选导出链接；系统滚动可保留专属文案。 */
export function RecordControls({ list, system = false }: { list: Controls; system?: boolean }) {
  return <div className="record-actions record-controls">
    <button type="button" className="plain" disabled={list.page === 1} onClick={() => list.setPage(list.page - 1)}>上一页</button>
    <span>第 {list.page} 页</span>
    <button type="button" className="plain" disabled={!list.hasMore} onClick={() => list.setPage(list.page + 1)}>下一页</button>
    <button type="button" className="plain" onClick={() => list.setPaused(!list.paused)}>
      {list.paused ? <Play aria-hidden="true" /> : <Pause aria-hidden="true" />}
      {list.paused ? (system ? '恢复滚动' : '恢复自动刷新') : (system ? '暂停滚动' : '暂停自动刷新')}
    </button>
    <DownloadMenu label="导出记录" links={['csv', 'json'].map(format => {
      const params = new URLSearchParams(list.query);
      params.set('format', format);
      return { href: `/api/${list.path}/export?${params}`, label: `导出 ${format.toUpperCase()}` };
    })} />
  </div>;
}

/** 按关键词标记 text 中的字面匹配；不解析 HTML，空关键词原样返回。 */
export function Highlight({ text, keyword }: { text?: string | null; keyword: string }) {
  if (!text || !keyword) return <>{text}</>;
  const literal = keyword.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  return <>{text.split(new RegExp(`(${literal})`, 'iu')).map((part, index) =>
    index % 2 ? <mark key={index}>{part}</mark> : part)}</>;
}

/** 以折叠 JSON 显示服务器已脱敏的 record；复制失败时提示手动复制。 */
export function RecordJson({ record, keyword }: { record: unknown; keyword: string }) {
  const [open, setOpen] = useState(false);
  return <details className="record-json" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>记录 JSON</summary>
    <RecordJsonContent record={record} keyword={keyword} open={open} />
  </details>;
}

/** 展示已脱敏的 record 并支持复制；open 为假时不序列化，复制失败时提示手动复制。 */
export function RecordJsonContent({ record, keyword, open }: { record: unknown; keyword: string; open: boolean }) {
  const [feedback, setFeedback] = useState('');
  const text = open ? JSON.stringify(record, null, 2) : '';
  async function copy() {
    try {
      if (navigator.clipboard) await navigator.clipboard.writeText(text);
      else {
        // 内网直连 HTTP 可能没有 Clipboard API，用可选中的临时控件兼容。
        const input = document.createElement('textarea');
        input.value = text;
        input.style.position = 'fixed';
        input.style.opacity = '0';
        document.body.append(input);
        try {
          input.select();
          if (!document.execCommand('copy')) throw new Error();
        } finally { input.remove(); }
      }
      setFeedback('已复制');
    } catch { setFeedback('无法访问剪贴板，请选中 JSON 手动复制'); }
  }
  return open ? <>
    <button type="button" className="plain" onClick={() => void copy()}>复制 JSON</button>
    {feedback && <span role="status">{feedback}</span>}
    <pre><Highlight text={text} keyword={keyword} /></pre>
  </> : null;
}
