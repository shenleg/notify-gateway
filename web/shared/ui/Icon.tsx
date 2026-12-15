// 使用同一套线性图标标记导航、状态和操作，无需外部资源。
const paths = {
  overview: 'M4 4h7v7H4z M15 4h5v7h-5z M4 15h7v5H4z M15 15h5v5h-5z',
  event: 'M3 12h4l3-8 4 16 3-8h4', send: 'm22 2-7 20-4-9-9-4 20-7ZM11 13 22 2',
  logs: 'M8 5h12M8 12h12M8 19h12M4 5h.01M4 12h.01M4 19h.01',
  source: 'M12 3v12m-4-4 4 4 4-4M4 15v5h16v-5',
  channel: 'M3 6h10m-3-3 3 3-3 3M3 18h10m-3-3 3 3-3 3M16 6h2a3 3 0 0 1 3 3v6a3 3 0 0 1-3 3h-2M3 12h15',
  rules: 'M5 4v16m7-16v16m7-16v16M3 9h4m3 6h4m3-6h4',
  template: 'M6 3h8l4 4v14H6z M14 3v5h4M9 12h6m-6 4h6',
  people: 'M16 8a4 4 0 1 1-8 0 4 4 0 1 1 8 0ZM5 20v-2a3 3 0 0 1 3-3h8a3 3 0 0 1 3 3v2',
  group: 'M4 5h16v11H9l-5 4z M8 9h8m-8 3h5',
  settings: 'M12 3 4 7v10l8 4 8-4V7z M12 3v5m-8 9 4-2m12 2-4-2M8 10l4-2 4 2v5l-4 2-4-2z',
  config: 'M3 6h18v12H3z M7 10l2 2-2 2m5 0h5',
  book: 'M12 6C9 4 6 4 3 5v14c3-1 6-1 9 1 3-2 6-2 9-1V5c-3-1-6-1-9 1v14',
  logout: 'M10 4H5v16h5m4-12 4 4-4 4m-5-4h9',
  refresh: 'M20 11a8 8 0 0 0-14-5L3 9m0-5v5h5m-4 4a8 8 0 0 0 14 5l3-3m0 5v-5h-5',
  close: 'm6 6 12 12M18 6 6 18', chevron: 'm6 9 6 6 6-6',
  check: 'm5 12 4 4L19 6', clock: 'M12 7v5l3 2m6-2a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z',
  warning: 'M12 8v5m0 3h.01M11 3 2 19a1 1 0 0 0 1 1h18a1 1 0 0 0 1-1L13 3a1 1 0 0 0-2 0Z',
  inbox: 'M4 4h16l2 10v5H2v-5z M2 14h6l2 2h4l2-2h6',
};

export type IconName = keyof typeof paths;

/** 以 name 返回装饰性图标；可访问名称由外层控件提供，不抛出异常。 */
export function Icon({ name }: { name: IconName }) {
  return <svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none"
    stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"><path d={paths[name]} /></svg>;
}
