# 接入通用入站 Webhook

把已有程序发出的 JSON 接入通知网关，再由网关按通知规则投递。即使开发包里附带了 SDK，**上报程序也只需发 HTTP 请求，不需要安装 SDK 或编写 Adapter**。

## 1. 配置事件源

在后台打开 **通知配置 → 事件源 → 通用入站 Webhook → 新建入站实例**。输入来源名称，选择 **Bearer 令牌**，填写独立的上报凭据。按下表填写字段路径：

| 表单项 | 示例值 |
| --- | --- |
| 业务标识路径 | `event_id` |
| 操作人路径 | `actor` |
| 发生时间路径（ISO 8601） | `occurred_at` |
| 事件类型路径 | `type` |

类型映射（JSON）：

```json
{"ones.notification": "ones.notification"}
```

业务字段映射（JSON）：

```json
{
  "kind": {"path": "kind"},
  "content": {"path": "content"}
}
```

创建并**启用**实例，复制对应的 `/hooks/<实例ID>` 地址。上报程序必须能访问这个地址；跨主机接入使用可达的 HTTPS 地址，不要照抄网关本机的回环地址。

## 2. 发送测试事件

在测试环境设置 `GATEWAY_WEBHOOK_URL` 和 `GATEWAY_WEBHOOK_TOKEN`，分别对应实例的完整上报地址和上面设置的令牌。从部署配置或凭据管理工具读取令牌，不要把实值写进代码或日志。

```sh
curl -sS -i "$GATEWAY_WEBHOOK_URL" \
  -H "Authorization: Bearer $GATEWAY_WEBHOOK_TOKEN" \
  -H 'Content-Type: application/json' \
  --data-binary @- <<'JSON'
{
  "event_id": "ones-message-8421",
  "actor": "user-alice",
  "occurred_at": "2026-12-16T10:30:00+08:00",
  "type": "ones.notification",
  "kind": "update_task_status",
  "content": "任务 #42 已进入产品验收\nhttps://ones.example/tasks/42"
}
JSON
```

首次接收返回 **HTTP `202`**，回执如下（追踪 ID 为示例）：

```json
{"trace_id":"0123456789abcdef0123456789abcdef","duplicate":false}
```

同一实例重试同一事件时使用原 `event_id`，再次收到 `202` 时会返回原 `trace_id` 和 `"duplicate": true`，不重复触发通知。同一工作项的另一次变化应使用新的 `event_id`。`202` 表示网关已接收，**不表示通知已送达**。

如果实例选用 **HMAC-SHA256**，用配置的凭据对发送的原始请求体字节做 HMAC-SHA256，把小写十六进制结果放到 `X-Webhook-Signature` 请求头，而不是发送 Bearer 头。

## 3. 配置并核对投递

1. 在 **消息模板** 新建模板，正文填写 `{{ data.content }}`。
2. 在 **通知规则** 选择该事件源和 `ones.notification`，绑定模板、投递渠道和固定测试目标。只想通知一种 ONES 操作时，可按 `data.kind` 筛选。先启用规则，再发送一个新 `event_id`；重复上报旧事件不会重新匹配规则。
3. 在 **事件记录** 用回执的 `trace_id` 查找事件，核对规则匹配。然后到 **投递记录** 和受控接收端核对消息；未匹配事件也有事件记录。

### 按账号投递给多人

如果转发报文带有 `"to_users": ["zhangsan", "lisi"]`，在原有业务字段映射中加入 `"recipients": {"path": "to_users"}`。解析后的 `data.recipients` 会保留字符串数组。在通知规则里添加「动态人员」，动态账号字段填 `data.recipients`，并在人员目录中为此事件源实例关联 `zhangsan` 和 `lisi`。网关会逐个查找人员并使用所选渠道投递，默认排除操作人。`[]` 表示没有动态收件人，仍会接收并记录事件。

### 字段与转发约定

- 路径用点号访问 JSON 对象，例如 `task.owner`。配置中引用的路径都必须存在。`actor`、事件类型与时间应为非空字符串；业务标识可以是非空字符串或整数。
- 业务字段可映射非空字符串、数字、布尔值或字符串数组。数组成员不能是空串、纯空白、其他类型或嵌套对象；数组不使用 `transform`，不支持映射对象或 `null`。单人投递仍可映射单个账号字符串，例如 `recipient` → `data.recipient`。
- 对于 ONES 等已有接收助手的来源，助手继续处理上游心跳和回执，只转发业务事件。测试通过后，再停用同一批通知的旧直发路径，避免双发。
