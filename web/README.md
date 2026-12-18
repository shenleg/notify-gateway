# 通知网关管理前端

在仓库根目录执行 `npm --prefix web ci` 和 `npm --prefix web run build`。构建产物为 `web/dist/main.js`、`web/dist/app.css` 和 `web/dist/favicon.svg`，由网关通过 `/assets` 同源提供。页面不从外网加载字体、图标或脚本。

- `app/`：页面入口、会话选择、后台骨架、hash 导航和 Tailwind 入口。
- `features/`：按使用场景组织页面、表单和局部样式。事件源、投递渠道、通讯录、通知策略、运行记录、日志和系统配置各自维护业务状态。
- `shared/`：同源 API、来源与渠道共用的适配器表单、通用控件及样式。通用控件不发业务请求。

新增管理页时，将业务组件放在对应功能目录，在 `app/Admin.tsx` 注册导航。按钮、状态徽章、加载和空状态优先复用 `shared/ui/controls.tsx`；确认弹窗、详情抽屉和菜单统一从 `shared/ui/overlays.tsx` 接入。
