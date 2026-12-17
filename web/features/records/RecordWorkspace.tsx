// 记录页共用的紧凑表格、独立滚动详情栏及列表单元格。
import { ChevronRight, FileText, X } from 'lucide-react';
import { useId, useRef, type ReactNode, type RefObject } from 'react';
import type { Tone } from '../../shared/ui/controls';

type Row = { id: string | number; cells: ReactNode[]; label: string };
type Column = { label: string; width?: string; className?: string };

/** 将摘要表与选中详情分栏显示；onSelect 接收行标识，关闭时接收 undefined。 */
export function RecordWorkspace({ label, detailTitle, columns, rows = [], selected, onSelect, detail, feedback, listRef }: {
  label: string; detailTitle: string; columns: Column[]; rows?: Row[]; selected?: Row['id'];
  onSelect: (id?: Row['id']) => void; detail?: ReactNode; feedback?: ReactNode; listRef?: RefObject<HTMLDivElement | null>;
}) {
  const detailId = useId();
  const heading = useRef<HTMLHeadingElement>(null);
  const body = useRef<HTMLDivElement>(null);
  const opener = useRef<HTMLButtonElement>(null);
  function open(id: Row['id'], trigger: HTMLButtonElement | null) {
    opener.current = trigger;
    onSelect(id);
    if (body.current) body.current.scrollTop = 0;
    // 窄屏详情在列表下方，打开后把键盘和视口带到详情标题。
    if (window.matchMedia('(max-width: 60rem)').matches) heading.current?.focus();
  }
  return <div className="record-workspace">
    <div className="record-list" ref={listRef} role="region" aria-label={label} tabIndex={0}>
      <table>
        <colgroup>{columns.map((column, index) => <col key={index} className={[column.width, column.className].filter(Boolean).join(' ')} />)}<col className="record-col-open" /></colgroup>
        <thead><tr>{columns.map((column, index) => <th key={index} scope="col" className={column.className}>{column.label}</th>)}
          <th scope="col"><span className="sr-only">详情</span></th></tr></thead>
        <tbody>{rows.map(row => <tr key={row.id} data-selected={selected === row.id || undefined} onClick={event => {
          if (event.target instanceof Element && event.target.closest('button, input, label, a')) return;
          open(row.id, event.currentTarget.querySelector('button'));
        }}>
          {row.cells.map((cell, index) => <td key={index} className={columns[index].className}>{cell}</td>)}
          <td><button type="button" className="plain record-icon" aria-label={row.label} aria-controls={detailId}
            aria-pressed={selected === row.id} onClick={event => open(row.id, event.currentTarget)}><ChevronRight aria-hidden="true" /></button></td>
        </tr>)}</tbody>
      </table>
      {feedback}
    </div>
    <aside className="record-inspector" id={detailId} aria-labelledby={`${detailId}-heading`}>
      <header><h2 ref={heading} id={`${detailId}-heading`} tabIndex={-1}><FileText size={15} aria-hidden="true" />{detailTitle}</h2>
        {detail && <button type="button" className="plain record-icon" aria-label="关闭详情" onClick={() => {
          onSelect();
          if (opener.current?.isConnected) opener.current.focus();
        }}><X aria-hidden="true" /></button>}</header>
      <div className="record-inspector-body" ref={body} key={selected}>
        {detail ?? <p className="record-inspector-empty">在列表中选择一条记录</p>}
      </div>
    </aside>
  </div>;
}

/** 显示带完整本地时间提示的紧凑时间值；value 为接口记录时间。 */
export function RecordTime({ value }: { value: string }) {
  const date = new Date(value);
  return <time dateTime={value} title={date.toLocaleString('zh-CN', { hour12: false })}>
    {date.toLocaleTimeString('zh-CN', { hour12: false })}</time>;
}

/** 用文字与色点表示状态；tone 只影响颜色，不改变状态语义。 */
export function RecordStatus({ tone = 'neutral', children }: { tone?: Tone; children: ReactNode }) {
  return <span className="record-status" data-tone={tone} title={typeof children === 'string' ? children : undefined}>{children}</span>;
}
