# 一致性备份与受控恢复

## 创建并转移快照

对已完成管理员初始化的实例执行。原网关可以继续接收事件和投递；命令从同一读事务取得有效配置、凭据、业务数据及后台可查询的运行日志。未生效的 YAML 草稿、一次性初始化凭据和外置 Adapter 代码不在快照内。外置 Adapter 按原版本单独转移和部署。

在当前主机上，以下示例假设 `./runtime` 是运行目录，`./backups` 是已存在的私有目录，且本地已有同一版本的 `notify-gateway:local` 镜像。非默认部署请替换路径，并设置与运行实例一致的 `GATEWAY_USER`（数字 `UID:GID`）。源运行目录需要允许写入，以便记下备份操作。目标快照目录必须不存在。

```sh
docker run --rm --pull=never --network none --user "${GATEWAY_USER:-0:0}" \
  --mount "type=bind,src=$PWD/runtime,dst=/runtime" \
  --mount "type=bind,src=$PWD/backups,dst=/backups" \
  notify-gateway:local python -m gateway.backup backup /runtime /backups/migration
```

成功后，把整个 `migration` 目录连同 `manifest.json` 转移到目标主机。快照没有加密，含管理员密码校验材料和渠道凭据；仅授权运维可读，使用受控的加密传输和存储，并保留私有文件权限。摘要只能检查完整性，不能验证来源。命令报错时不要使用未完成的副本。

## 恢复与核对

在目标主机导入同一版本的镜像，把可信快照放在 `./backups/migration`，并准备已存在的私有目标父目录 `./restored`。命令拒绝覆盖现有目录，包括空目录。未使用容器时，可在同版本网关代码和依赖环境中运行同样的 `python -m gateway.backup backup 源运行目录 快照目录` 与 `python -m gateway.backup restore 快照目录 新运行目录`。

```sh
docker run --rm --pull=never --network none --user "${GATEWAY_USER:-0:0}" \
  --mount "type=bind,src=$PWD/backups/migration,dst=/snapshot,readonly" \
  --mount "type=bind,src=$PWD/restored,dst=/restored" \
  notify-gateway:local python -m gateway.backup restore /snapshot /restored/runtime
```

先在隔离环境用 `GATEWAY_DIR=./restored/runtime` 启动目标实例，再用原管理员账号和密码重新登录；旧会话不再有效。核对后台的有效配置、配置历史和操作日志；恢复操作能在目标实例查询，创建备份操作能在源实例查询。正式切换前，停止向源实例上报事件并停止源实例；不要同时让两台处理正式流量。快照只覆盖当时已经提交的数据，源实例在此之后收到的事件不在其中。

- **已成功或已取消的任务**保留原状态，不进入恢复发送队列。**内网通部分提交（`partial`）或获传输确认（`transport_acknowledged`）的任务**也保留原状态，不进入可重发队列；传输确认不代表实际收件。
- **其他快照内任务**显示“恢复后待核对”及备份时的状态，原机的自动重试时间不沿用；备份时在途的尝试显示“结果未知”。尚未结算的事件也保持待核对，不自动生成投递任务。
- 按追踪 ID 核对原机记录，按投递标识核对接收端。只对允许再次尝试的“恢复后待核对”任务，在事件详情选择对应任务并确认。恢复前仍在途或结果未知的内网通任务只能人工核对，不提供恢复重试；不可确认未提交时，不要以重放代替补发。一次确认只安排一次尝试，沿用原投递标识、地址与正文；即使结果未知或暂时失败也不触发自动重试。确认操作与尝试结果可分别在操作日志与投递记录查询。
