// 展示有序规则、模拟命中状态和组内排序操作。
import { ArrowDown, ArrowUp, GripVertical, Settings2 } from 'lucide-react';
import { useState } from 'react';
import type { Draft, RuleMatchResult } from './ruleTypes';

const resultLabel = {
  matched: '已命中', stopped: '命中并停止', filtered: '条件不符', unmatched: '未命中',
  closed: '投递已关闭', skipped: '未执行',
} satisfies Record<RuleMatchResult['status'] | 'skipped', string>;

function ruleTitle(route: Draft) {
  return route.name?.trim() || route.id || '未命名规则';
}

/** 按顺序呈现当前来源的 routes；有有效模拟 results 时标记节点，onMove 接收组内索引，onOpen 接收草稿标识。 */
export function RulePipeline({ routes, busy, results, onMove, onOpen }: {
  routes: Draft[]; busy: boolean; results?: RuleMatchResult[]; onMove: (from: number, to: number) => void;
  onOpen: (key: number) => void;
}) {
  const [drag, setDrag] = useState<number>();
  const [slot, setSlot] = useState<{ index: number; after: boolean }>();
  const [announcement, setAnnouncement] = useState('');
  const byId = new Map(results?.map(result => [result.rule_id, result]));
  function resetDrag() { setDrag(undefined); setSlot(undefined); }
  function move(from: number, to: number) {
    if (from === to) return;
    onMove(from, to);
    setAnnouncement(`${ruleTitle(routes[from])}已移到第 ${to + 1} 位`);
  }

  return <>
    <div className="rule-flow-scroll" role="region" aria-label="规则流水线" tabIndex={0}>
      <div className="rule-flow-entry"><ArrowDown aria-hidden="true" /> {results ? '本次模拟' : '事件进入'}</div>
      <ol className="rule-flow" aria-label="规则匹配顺序">
        {routes.map((route, index) => {
          const title = ruleTitle(route);
          const tone = !route.enabled ? 'off' : route.stop ? 'stop' : 'on';
          const result = byId.get(route.id);
          // 模拟先跳过已停用规则，命中停止规则后不再返回余下启用规则的结果。
          const outcome = results && route.enabled ? result?.status ?? 'skipped' : undefined;
          const state = outcome ? resultLabel[outcome] : !route.enabled ? '已停用' : route.stop ? '匹配后停止' : '已启用';
          return <li key={route.key} className="rule-node" data-tone={tone} data-result={outcome} data-dragging={drag === index || undefined}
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
                <span><code>{route.event_type || '未选事件类型'}</code></span>
              </div>
              <span className="rule-node-state" title={result?.reason}>{state}</span>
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
