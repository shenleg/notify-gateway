# 安装前离线验证 Adapter

本工具只运行公开契约，不启动网关，不读取生产配置，不安装依赖。适用于经审查的外置代码；共享加载器不是沙箱，`--network none` 和只读挂载不能代替代码审查。只使用虚构报文、目标和凭据。

## 在目标镜像中运行

从开发包解压根目录运行。将 `IMAGE` 改为已导入的、与开发包匹配的网关运行镜像。

```sh
(
  set -e
  IMAGE=notify-gateway:local
  for example in source:examples/sources/build channel:examples/channels/robot; do
    kind=${example%%:*}
    folder=${example#*:}
    docker run --rm --pull never --network none --no-healthcheck --read-only \
      --mount "type=bind,src=$PWD/$folder,dst=/candidate,readonly" \
      --workdir /app --entrypoint python "$IMAGE" \
      -B -m gateway.adapter_contract "$kind" /candidate
  done
)
```

每次只挂载一个候选目录；不要挂载 `/runtime`、其他 Adapter、宿主机套接字或真实凭据。渠道示例仅与同一临时容器内的 `127.0.0.1` 接收端通讯。

配套镜像已内置工具和 SDK；只挂载候选目录，不覆盖镜像内的公开接口或工具。

工具打印通过的用例名，失败时返回 `1` 并报告清单或 `cases[n]`（从 1 开始）的检查位置。参数错误返回 `2`。检查通过不代表已安装，也不验证运行中的实例配置、持久化去重、重试或投递记录；这些在独立的安装联调环境确认。

## 为自己的 Adapter 写用例

候选目录保留 `manifest.json` 和 `adapter.py`，旁边放 `contract.json`。工具使用与网关相同的清单、依赖和入口检查；一次只校验一个候选，能发现与内置标识冲突，不能发现候选与未挂载外置 Adapter 的重名。清单 `requires` 列模块名而非包名，必须在镜像中可导入；不要附带第三方库。工具不扫描源码，也不证明运行时所有分支都具备依赖。

- **两类共用**：`settings` 放普通表单项，`credentials` 放虚构凭据。两组合起来必须覆盖必填项，且不能把同一字段放到两组。`cases` 为用例列表，`name` 使用短标题，不放敏感数据。
- **来源**：每条用例的 `body` 是签名前的原始文本（UTF-8），`headers` 给出虚构头。`expect` 取 `event`（附预期完整 `event` 信封）、`signature`（期望 `PermissionError`）或 `field`（附 `InvalidField.path` 对应的 `field`）。成功样例要覆盖清单示例和声明的规则字段、模板变量；同一事件重投应有不同请求但相同信封，独立变化必须产生不同 `event_id`。改动正文后重新用测试密钥签名。字段路径的规则和模板边界见[来源开发指南](source-guide.md#声明字段)。
- **HTTP 渠道**：`settings.address` 使用 `http://127.0.0.1:{port}/…`，工具填入临时端口；`message`、`notification_id` 和 `delivery_id` 是传给 `send` 的固定输入。`request` 声明预期 `method`（默认 `POST`；另支持 `PUT`、`PATCH`）、`path`、`headers`，以及 `json` 或原样 `body`。用例以 `reply` 指定 HTTP 状态（可附 `reply_headers` 和 `reply_body`）；`null` 表示读到请求后断开，`connection_error: true` 使用不监听的本地端口。每条用例声明预期 `expect` 和可选 `http_status`，覆盖五种 `SendStatus`。非 HTTP 渠道应沿公开 `ChannelRequest` / `SendResult` 接口另写本地协议夹具，本工具的回环接收端不模拟其他协议。

## 开发包清单

归档保持以下相对路径，不含核心应用、运行数据或依赖二进制：

- `release.json`（镜像发行指纹和接口版本）、`README.md`（离线开发与安装）、`AGENTS.md`（代码助手指引）
- `docs/adapters/inbound-webhook.md`（HTTP 上报）、`docs/adapters/jenkins-notification.md`（Jenkins 通知）、`docs/adapters/contract.md`（本文）、`docs/adapters/source-guide.md`（来源开发）、`docs/adapters/faq.md`（常见问题）、`GLOSSARY.md`（术语）
- `gateway/field_paths.py`（契约检查使用的共享字段路径）
- `gateway/adapter_sdk.py`（接口与类型）和 `gateway/adapter_contract.py`（独立命令）
- `examples/sources/build/`、`examples/channels/robot/`（可运行示例与虚构夹具）
- `templates/source/`、`templates/channel/`（工程模板，默认拒收或不发送）
- `requirements.txt`（目标镜像的 Python 依赖锁定清单，用于核对，不用于现场安装）
