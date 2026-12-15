# 通知网关后端

`app.py` 是应用装配入口，负责注册配置校验、挂载路由并启动后台处理。新增功能时，将实现放在对应业务包，再在入口注册需要装配的部分。

| 子包 | 职责 |
| --- | --- |
| `ingress/` | 事件源实例、通用入站 Webhook、Gitea 事件解析 |
| `policy/` | 路由规则、通知控制、消息模板、人员与群聊目标解析 |
| `processing/` | 事件持久化与去重、事件重放、后台队列工作循环 |
| `delivery/` | 渠道实例、投递任务、补发与各渠道的单次投递 |
| `records/` | 日志、查询与导出、处理时间线、概览和历史留存 |
| `runtime/` | 会话、配置校验、SQLite 存储、适配器表单设置与开发包发行 |

包根保留公开入口：`gateway.app:create_app`、`python -m gateway.backup`、`gateway.adapter_sdk` 和 `python -m gateway.adapter_contract`。`field_paths.py` 是独立开发包包含的共享字段路径实现。内部子包不进入开发包白名单，但参与运行发行指纹计算。
