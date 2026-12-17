// 日志查询的三种紧凑表格；沿用原有筛选、分页与刷新机制。
import { useEffect, useRef, useState, type ReactNode } from 'react';
import type { Audit } from '../../shared/api/api';
import { ListFeedback } from '../../shared/ui/controls';
import { Highlight, RecordControls, RecordFilters, RecordJsonContent, useRecordList } from '../records/RecordFilters';
import { RecordStatus, RecordTime, RecordWorkspace } from '../records/RecordWorkspace';
import { AuditSummary } from './AuditTable';

type SystemEntry = { id: number; time: string; level: string; message: string };
type AccessEntry = { id: number; time: string; method: string; path: string; status: number; duration_ms: number };
type LogRow = { id: number; time: string };
type LogKind = 'system' | 'audit' | 'access';
const timeColumn = { label: '时间', width: 'record-col-time' };

function LogList<T extends LogRow>({ kind, path, label, empty, columns, cells, summary }: {
  kind: LogKind; path: string; label: string; empty: string;
  columns: { label: string; width?: string; className?: string }[];
  cells: (row: T, keyword: string) => ReactNode[]; summary: (row: T, keyword: string) => ReactNode;
}) {
  const system = kind === 'system';
  const box = useRef<HTMLDivElement>(null);
  const list = useRecordList<T>(path, system ? { interval: 1000 } : {});
  const [selected, setSelected] = useState<number>();
  const rows = system ? list.rows?.slice().reverse() : list.rows;
  const entry = rows?.find(row => row.id === selected);
  const latest = list.rows?.[0]?.id;
  useEffect(() => {
    if (system && !list.paused && list.page === 1 && box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [system, latest, list.paused, list.page]);
  return <>
    <RecordFilters kind={kind} onApply={query => { setSelected(undefined); list.apply(query); }} />
    <RecordControls list={{ ...list, setPage: page => { setSelected(undefined); list.setPage(page); } }} system={system} />
    {list.error && <p role="alert">{list.error}</p>}
    <RecordWorkspace label={label} detailTitle="日志详情" selected={entry?.id} listRef={box}
      onSelect={id => setSelected(typeof id === 'number' ? id : undefined)} columns={[timeColumn, ...columns]}
      rows={rows?.map(row => ({ id: row.id, label: `查看日志详情 #${row.id}`, cells: [<RecordTime value={row.time} />, ...cells(row, list.keyword)] }))}
      feedback={<ListFeedback rows={rows} error={list.error} loading={`正在加载${label}…`} empty={empty} />}
      detail={entry && <>
        <p className="record-log-meta"><time dateTime={entry.time}>{new Date(entry.time).toLocaleString('zh-CN', { hour12: false })}</time>
          <code>#{entry.id}</code></p>
        <div className="record-log-summary">{summary(entry, list.keyword)}</div>
        <div className="record-json"><h3>记录 JSON</h3><RecordJsonContent record={entry} keyword={list.keyword} open /></div>
      </>} />
  </>;
}

function AuditStatus({ row }: { row: Audit }) {
  return <RecordStatus tone={row.success === true ? 'success' : row.success === false ? 'danger' : 'neutral'}>
    {row.success === true ? '成功' : row.success === false ? '失败' : '***'}</RecordStatus>;
}

/** 显示可筛选的操作日志；读取失败时在列表上方提示。 */
export function AuditLogs() {
  return <LogList<Audit> kind="audit" path="admin/audit" label="操作记录" empty="暂无操作记录"
    columns={[{ label: '结果', width: 'record-col-log-status' }, { label: '账号', width: 'record-col-context', className: 'record-secondary' }, { label: '操作' }]}
    cells={(row, keyword) => [<AuditStatus row={row} />, <span title={row.actor}><Highlight text={row.actor} keyword={keyword} /></span>,
      <AuditSummary entry={row} keyword={keyword} compact />]}
    summary={(row, keyword) => <><AuditStatus row={row} /><p>{row.actor}</p><AuditSummary entry={row} keyword={keyword} /></>} />;
}

function accessTone(status: number) { return status >= 500 ? 'danger' : status >= 400 ? 'warning' : 'neutral'; }

/** 显示可筛选的访问日志；详情保留完整路径与请求耗时。 */
export function AccessLogs() {
  return <LogList<AccessEntry> kind="access" path="admin/logs/access" label="访问日志" empty="暂无访问日志"
    columns={[{ label: '状态', width: 'record-col-log-status' }, { label: '方法', width: 'record-col-method' }, { label: '路径' },
      { label: '耗时', width: 'record-col-method', className: 'record-secondary' }]}
    cells={(row, keyword) => [<RecordStatus tone={accessTone(row.status)}>{row.status}</RecordStatus>, <code>{row.method}</code>,
      <code title={row.path}><Highlight text={row.path} keyword={keyword} /></code>, <span>{row.duration_ms} ms</span>]}
    summary={(row, keyword) => <><RecordStatus tone={accessTone(row.status)}>{row.status}</RecordStatus>
      <p><code>{row.method} <Highlight text={row.path} keyword={keyword} /></code></p><p>耗时 {row.duration_ms} ms</p></>} />;
}

/** 显示实时系统日志；首页按原有方式自动滚至最新日志，可暂停。 */
export function SystemLogs() {
  return <LogList<SystemEntry> kind="system" path="admin/logs/system" label="系统日志" empty="暂无系统日志"
    columns={[{ label: '级别', width: 'record-col-log-status' }, { label: '消息' }]}
    cells={(row, keyword) => [<RecordStatus tone={row.level === 'ERROR' ? 'danger' : 'neutral'}>{row.level}</RecordStatus>,
      <code title={row.message}><Highlight text={row.message} keyword={keyword} /></code>]}
    summary={(row, keyword) => <><RecordStatus tone={row.level === 'ERROR' ? 'danger' : 'neutral'}>{row.level}</RecordStatus>
      <p><Highlight text={row.message} keyword={keyword} /></p></>} />;
}
