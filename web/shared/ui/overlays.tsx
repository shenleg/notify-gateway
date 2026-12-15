// 将 Radix 的焦点管理和键盘交互收口到工作台的浮层样式。
import * as AlertDialog from '@radix-ui/react-alert-dialog';
import * as Dialog from '@radix-ui/react-dialog';
import * as DropdownMenu from '@radix-ui/react-dropdown-menu';
import { useRef, type ReactNode, type RefObject } from 'react';
import { Button } from './controls';
import { Icon } from './Icon';

type Floating = { open: boolean; title: string; onClose: () => void; children: ReactNode };

function restoreFocus(event: Event, target: HTMLElement | null) {
  event.preventDefault();
  // 提交后列表可能刷新并移除原按钮，此时回到工作区而不是丢失焦点。
  queueMicrotask(() => {
    if (target?.isConnected && !target.matches(':disabled')) target.focus();
    else document.getElementById('admin-content')?.focus();
  });
}

/** 呈现确认操作；busy 时禁用提交和关闭。异步打开时可用 returnFocus 指定原入口。 */
export function ConfirmDialog({ open, title, onClose, children, confirm, onConfirm, cancel = '取消', busy, returnFocus }:
  Floating & { confirm: string; onConfirm: () => void; cancel?: string; busy?: boolean;
    returnFocus?: RefObject<HTMLElement | null> }) {
  const opener = useRef<HTMLElement | null>(null);
  // 遮罩和滚动锁用外部样式，保留网关禁止内联样式的 CSP。
  return <AlertDialog.Root open={open} onOpenChange={next => { if (!next && !busy) onClose(); }}>
    <AlertDialog.Portal>
      {open && <div className="overlay" aria-hidden="true" />}
      <AlertDialog.Content className="modal"
        onOpenAutoFocus={() => { opener.current = document.activeElement as HTMLElement | null; }}
        onCloseAutoFocus={event => restoreFocus(event, returnFocus?.current ?? opener.current)}>
        <AlertDialog.Title>{title}</AlertDialog.Title>
        <AlertDialog.Description asChild><div className="modal-description">{children}</div></AlertDialog.Description>
        <div className="modal-actions">
          <AlertDialog.Cancel asChild><Button type="button" variant="secondary" disabled={busy}>{cancel}</Button></AlertDialog.Cancel>
          <Button type="button" variant="danger" busy={busy} onClick={onConfirm}>{confirm}</Button>
        </div>
      </AlertDialog.Content>
    </AlertDialog.Portal>
  </AlertDialog.Root>;
}

/** 返回可独立滚动的侧边抽屉；Esc、关闭按钮和遮罩均调用 onClose。 */
export function Drawer({ open, title, onClose, children, closeLabel = '关闭' }: Floating & { closeLabel?: string }) {
  const opener = useRef<HTMLElement | null>(null);
  return <Dialog.Root open={open} onOpenChange={next => { if (!next) onClose(); }}>
    <Dialog.Portal>
      {open && <div className="overlay" aria-hidden="true" />}
      <Dialog.Content className="drawer" aria-describedby={undefined}
        onOpenAutoFocus={() => { opener.current = document.activeElement as HTMLElement | null; }}
        onCloseAutoFocus={event => restoreFocus(event, opener.current)}>
        <div className="drawer-heading">
          <Dialog.Title>{title}</Dialog.Title>
          <Dialog.Close asChild><Button type="button" variant="ghost" aria-label={closeLabel}><Icon name="close" /></Button></Dialog.Close>
        </div>
        <div className="drawer-body">{children}</div>
      </Dialog.Content>
    </Dialog.Portal>
  </Dialog.Root>;
}

/** 以 label 打开下载菜单；links 携带同源地址，浏览器按原下载链接处理。 */
export function DownloadMenu({ label, links }: { label: string; links: { href: string; label: string }[] }) {
  return <DropdownMenu.Root modal={false}>
    <DropdownMenu.Trigger asChild><Button type="button" variant="secondary">{label}<Icon name="chevron" /></Button></DropdownMenu.Trigger>
    <DropdownMenu.Portal>
      <DropdownMenu.Content className="dropdown" align="end" sideOffset={6}>
        {links.map(link => <DropdownMenu.Item asChild key={link.href}>
          <a href={link.href} download>{link.label}</a>
        </DropdownMenu.Item>)}
      </DropdownMenu.Content>
    </DropdownMenu.Portal>
  </DropdownMenu.Root>;
}
