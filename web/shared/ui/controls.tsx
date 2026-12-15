// 管理后台共享的按钮、状态徽章和异步列表反馈。
import type { ComponentProps, ReactNode } from 'react';
import { Icon, type IconName } from './Icon';

/** 为原生按钮增加 variant 与 busy 反馈；其余参数原样转发，不改变表单提交语义。 */
export function Button({ variant = 'primary', busy = false, disabled, children, ...props }:
  ComponentProps<'button'> & { variant?: 'primary' | 'secondary' | 'ghost' | 'danger'; busy?: boolean }) {
  return <button {...props} data-variant={variant} aria-busy={busy || undefined} disabled={disabled || busy}>
    {busy && <span className="spinner" aria-hidden="true" />}{children}
  </button>;
}

const marks = { success: 'check', info: 'clock', warning: 'warning', danger: 'close', neutral: 'inbox' } satisfies Record<string, IconName>;
export type Tone = keyof typeof marks;

/** 返回带有 tone 图标的文字徽章；children 传入状态名称，不依赖颜色区分。 */
export function Badge({ tone = 'neutral', children }: { tone?: Tone; children: ReactNode }) {
  return <span className="badge" data-tone={tone}><Icon name={marks[tone]} />{children}</span>;
}

/** 返回可播报的加载状态，children 说明当前读取对象。 */
export function Loading({ children }: { children: ReactNode }) {
  return <div className="loading-state" role="status"><span className="spinner" aria-hidden="true" />{children}</div>;
}

/** 返回空列表提示，children 可同时说明下一步操作。 */
export function Empty({ children }: { children: ReactNode }) {
  return <div className="empty-state" role="status"><Icon name="inbox" /><span>{children}</span></div>;
}

/** 根据 rows 区分加载与空列表；有数据或已有 error 时不插入反馈。 */
export function ListFeedback({ rows, error, loading, empty }: {
  rows: readonly unknown[] | undefined; error?: string; loading: string; empty: string;
}) {
  if (error) return null;
  if (!rows) return <Loading>{loading}</Loading>;
  return rows.length ? null : <Empty>{empty}</Empty>;
}
