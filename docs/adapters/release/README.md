# 离线开发与安装

先按[通用入站 Webhook 接入指南](docs/adapters/inbound-webhook.md)验证能否直接上报事件；Jenkins 可直接使用镜像内置的[通知插件接入指南](docs/adapters/jenkins-notification.md)。出站也优先用通用 Webhook 验证。只有专属验签、复杂字段转换或特殊响应无法用配置表达时，才编写外置 Adapter。开发包不含网关核心和第三方依赖。

## 1. 核对发行版

从目标网关的「开发指南」下载 ZIP，核对页面的 SHA-256；解压后核对 `release.json` 的 `image_version` 和 `api_version`。`image_version` 是网关应用、前端构建和开发资料的发行内容指纹，不是 Docker tag 或 OCI 镜像 ID。使用运维提供的同一运行镜像；`requirements.txt` 列出镜像的 Python 3.13 生产依赖版本，仅供核对，不在内网执行安装。

## 2. 编写清单和代码

从 `templates/source/` 或 `templates/channel/` 复制起步目录。每个 Adapter 需要 `manifest.json` 和 `adapter.py`；完整可运行示例位于 `examples/sources/build/` 和 `examples/channels/robot/`。入口从 `gateway.adapter_sdk` 导入类型，不复制 SDK 到候选目录。

- 清单 `id` 由小写字母开头，可含小写字母、数字、`_`、`-`，在同方向内唯一，不得与内置类型冲突；`version` 是 Adapter 自身版本，`api_version` 必须匹配 `release.json`。`requires` 列出镜像中可用的依赖模块名。
- `settings` 是设置键到 `{label, required, sensitive}` 的映射，默认必填、非敏感。后台根据 `label` 生成文本输入，根据 `sensitive` 生成凭据输入；凭据不写普通 YAML，也不回填。`example` 只放虚构 JSON 对象。
- 来源声明 `events`（事件类型到中文名）以及 `rule_fields`、`template_variables`（字段路径到说明）。同步 `parse(SourceRequest)` 用小写请求头和原始字节验签，失败抛 `PermissionError`；字段错误抛 `InvalidField`，只填静态路径。返回 `SourceEvent`，用重投不变、独立变化不同的 `event_id`，不使用请求编号或追踪 ID。
- 渠道必须声明普通必填项 `address`；固定目标不从事件中取。同步 `send(ChannelRequest)` 只执行一次尝试，返回 `SendResult`。未连接用 `connection_error`，暂时拒绝用 `temporary`，已发出但结果不明用 `unknown`，不可恢复的拒绝用 `permanent`，确认接收用 `success`。核心处理重试；使用传入的 `delivery_id`，不生成新的标识，也不把凭据写进结果。

## 3. 隔离验证

按 `docs/adapters/contract.md` 在同一运行镜像中运行契约命令，不挂载生产数据或凭据。先跑两个示例，再为自己的 Adapter 写 `contract.json`，验证来源验签、字段和业务去重语义，以及渠道请求和响应分类。

## 4. 安装并正式联调

由部署人员审查源码后，将候选目录放到只读挂载 `/adapters/sources/<目录>` 和 `/adapters/channels/<目录>`。不挂载开发包内的 `gateway/`，不重建镜像。镜像内置的受信适配器使用独立目录（镜像内 `/app/adapters`），不会因挂载 `/adapters` 被遮蔽；外置目录不得使用内置 Adapter 或内置来源类型标识，否则该项不生效并记录安全诊断。重启一次，在「事件源」「投递渠道」检查名称、版本、动态表单和加载错误；重复标识、缺少依赖和不兼容接口应修正后再重启。

新发现的 Adapter 没有启用的实例。在后台创建实例、填写普通设置和独立凭据，启用并保存；绑定通知规则的固定目标或动态目标、投递渠道和模板。用配置的上报地址发一条带测试签名的虚构事件，在受控接收端核对正文、通知标识、投递标识，再到「事件记录」或「投递记录」查看同一处理时间线，记录追踪 ID 与投递标识。测试发送不能替代正式上报验证。

## 延伸阅读

- [来源开发指南](docs/adapters/source-guide.md)：从验签到事件去重，以及如何声明规则字段和模板变量。
- [领域术语](GLOSSARY.md)：事件、通知与投递的边界。
- [常见问题](docs/adapters/faq.md)：安装、失载、字段路径和验收排查。
