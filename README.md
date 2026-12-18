# 内网消息通知网关

把 Gitea 和其他内网系统的事件集中接入，再按通知策略发送到内网通单聊或群聊、邮件（SMTP）或通用出站 Webhook。例如，把指定仓库的主分支推送发给团队群，把评审请求发给被请求评审的人，不必在每个事件源里分别维护收件人和消息格式。

## 快速开始

### 启动并创建管理员

在装有 Docker 和 Docker Compose 的联网机器上，从仓库根目录构建并启动。下面以当前用户运行，便于在宿主机读取一次性初始化凭据：

```sh
mkdir -p runtime
export GATEWAY_USER="$(id -u):$(id -g)"
docker build -t notify-gateway:local .
docker compose up -d --wait
```

打开 <http://127.0.0.1:8080>，用宿主机 `runtime/credentials/bootstrap` 中的凭据创建管理员。默认只监听本机；远程访问请使用受信的 HTTPS 反向代理，保留原始 Host 和协议。配置、凭据和历史记录都在 `runtime/`，重建容器时保留整个目录。内网机器无需联网构建，见[离线安装与镜像升级](docs/offline-upgrade.md)。

### 跑通第一条通知

首次配置可跟随[上手指南：把 Gitea 推送发到测试邮箱](docs/getting-started.md)，按实际后台字段配置并验证第一条通知。流程速览：

1. 在「投递渠道」添加并启用一个渠道，向你控制的测试目标发送测试消息，确认接收端收到。
2. 在「事件源」添加并启用 Gitea 事件源。将页面给出的 Webhook 地址和相同的密钥填到 Gitea，订阅推送事件。地址必须能从 Gitea 所在的机器访问；如果接入的是其他系统，可按[通用入站 Webhook 接入指南](docs/adapters/inbound-webhook.md)配置字段映射。
3. 在「通知规则」新增并启用一条路由规则，为选定事件指定通知目标、投递渠道和消息模板。接入 Gitea 时，可在「从示例创建」选择「代码推送」，填入实际仓库、分支、渠道和通知目标。触发一次匹配的事件，在「事件记录」查看处理时间线，在「投递记录」核对发送结果，并在接收端确认收到。

## 通知配置注意事项

### Gitea PR 合并与 Push 通知重叠

一次 PR 合并可能同时产生 `gitea.pull_request.merged` 和目标分支的 `gitea.push`。网关会分别记录并匹配这两条事件；如果两条路由规则都命中，就会发两条通知。事件去重和「匹配后停止」不会跨这两条事件生效。

- **目标分支只通过 PR 更新**：保留 PR 合并规则。如果 Push 规则只覆盖该分支，停用该规则；如果还要通知其他分支，在 Push 规则的「组合条件（JSON）」中保留仓库条件，并将分支条件改为排除该分支，例如 `{"field":"branch","op":"ne","value":"main"}`。无需取消 Gitea 的 Push 订阅，后台仍可查到 Push 事件。注意，这也会静默掉直接推送到 `main` 的通知。
- **同一分支的直接推送也要通知**：现有规则无法可靠区分普通 Push 和合并产生的 Push。不要按提交标题过滤。若要支持这种配置，先用实收报文验证能否按事件源、仓库、目标分支和提交 SHA 关联两个事件；确认可行后，再考虑给先到的 Push 留一个短暂等待窗口，仅在确认关联时抑制通知，无法关联时照常发送。此方案尚未实现。

## 文档

- **运维**：[离线安装与镜像升级](docs/offline-upgrade.md) · [一致性备份与受控恢复](docs/backup-restore.md) · [内网通投递验收](docs/nwt-acceptance.md)
- **适配器开发**：[离线开发与安装](docs/adapters/release/README.md) · [适配器契约](docs/adapters/contract.md)
- **项目开发**：[领域术语](GLOSSARY.md) · [后端模块](gateway/README.md) · [管理前端构建](web/README.md)
