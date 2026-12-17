// 紧凑路由流水线：按匹配顺序展示草稿，提供拖放和按钮排序。
import { ArrowDown, ArrowUp, GripVertical, Settings2 } from 'lucide-react';
import { useState } from 'react';
import type { Draft, Instance } from './ruleTypes';

/** 呈现有序 routes；onMove 接收拖动前的索引及最终索引，onOpen 接收稳定草稿标识。 */
export function RulePipeline({ routes, sources, busy, onMove, onOpen }: {
  routes: Draft[]; sources: Instance[]; busy: boolean; onMove: (from: number, to: number) => void;
  onOpen: (key: number) => void;
}) {
  const [drag, setDrag] = useState<number>();
  const [slot, setSlot] = useState<{ index: number; after: boolean }>();
  const [announcement, setAnnouncement] = useState('');
  const names = new Map(sources.map(source => [source.id, source.name]));
  function resetDrag() { setDrag(undefined); setSlot(undefined); }
  function move(from: number, to: number) {
    if (from === to) return;
    onMove(from, to);
    setAnnouncement(`${routes[from].id || '未命名规则'}已移到第 ${to + 1} 位`);
  }

  return <>
    <div className="rule-flow-scroll" role="region" aria-label="规则流水线" tabIndex={0}>
      <div className="rule-flow-entry"><ArrowDown aria-hidden="true" /> 事件进入</div>
      <ol className="rule-flow" aria-label="规则匹配顺序">
        {routes.map((route, index) => {
          const title = route.id || '未命名规则';
          const tone = !route.enabled ? 'off' : route.stop ? 'stop' : 'on';
          const state = !route.enabled ? '已停用' : route.stop ? '匹配后停止' : '已启用';
          return <li key={route.key} className="rule-node" data-tone={tone} data-dragging={drag === index || undefined}
            data-drop={slot?.index === index ? slot.after ? 'after' : 'before' : undefined}
            onDragOver={event => {
              if (busy || drag === undefined) return;
              event.preventDefault();
              event.dataTransfer.dropEffect = 'move';
              const bounds = event.currentTarget.getBoundingClientRect();
              const after = event.clientY >= bounds.top + bounds.height / 2;
              const insertion = index + Number(after);
              const destination = insertion - Number(insertion > drag);
              setSlot(destination === drag ? undefined : { index, after });
            }} onDrop={event => {
              if (busy || drag === undefined) return;
              event.preventDefault();
              const bounds = event.currentTarget.getBoundingClientRect();
              const insertion = index + Number(event.clientY >= bounds.top + bounds.height / 2);
              move(drag, insertion - Number(insertion > drag));
              resetDrag();
            }}>
            <span className="rule-order" aria-hidden="true">{String(index + 1).padStart(2, '0')}</span>
            <div className="rule-node-card" onDoubleClick={event => {
              if (busy || (event.target instanceof Element && event.target.closest('button'))) return;
              event.currentTarget.querySelector<HTMLButtonElement>('.rule-node-settings')?.focus();
              onOpen(route.key);
            }}>
              <span className="rule-grip" draggable={!busy} title={`拖动 ${title} 排序`}
                onDragStart={event => {
                  event.dataTransfer.effectAllowed = 'move';
                  event.dataTransfer.setData('text/plain', String(route.key));
                  event.dataTransfer.setDragImage(event.currentTarget.parentElement!, 16, 16);
                  setDrag(index);
                }} onDragEnd={resetDrag}><GripVertical aria-hidden="true" /></span>
              <div className="rule-node-text">
                <strong title={title}>{title}</strong>
                <span title={`${names.get(route.source_id) ?? (route.source_id || '未选事件源')} / ${route.event_type || '未选事件类型'}`}>
                  {names.get(route.source_id) ?? (route.source_id || '未选事件源')} / <code>{route.event_type || '未选事件类型'}</code>
                </span>
              </div>
              <span className="rule-node-state">{state}</span>
              <div className="rule-node-actions">
                <button type="button" className="plain" title="上移" aria-label={`上移 ${title}`} disabled={busy || index === 0}
                  onClick={() => move(index, index - 1)}><ArrowUp aria-hidden="true" /></button>
                <button type="button" className="plain" title="下移" aria-label={`下移 ${title}`} disabled={busy || index === routes.length - 1}
                  onClick={() => move(index, index + 1)}><ArrowDown aria-hidden="true" /></button>
                <button type="button" className="plain rule-node-settings" aria-label={`第 ${index + 1} 条规则设置：${title}`}
                  disabled={busy} onClick={() => onOpen(route.key)}><Settings2 aria-hidden="true" />设置</button>
              </div>
            </div>
          </li>;
        })}
      </ol>
    </div>
    <span className="sr-only" role="status">{announcement}</span>
  </>;
}
