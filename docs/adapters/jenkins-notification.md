# 接入 Jenkins 通知

网关镜像内置 **Jenkins 通知** 来源适配器（标识 `jenkins-notification`），直接接收 `jenkinsci/notification-plugin` **1.18** 的 HTTP JSON 上报。管理员只需创建事件源实例并启用，无需编写 Adapter、字段映射或重建镜像。

## 1. 创建事件源实例

在后台打开 **通知配置 → 事件源**，在 **Jenkins 通知** 卡片中填写实例名称、独立的 **用户名** 和 **密码**，点击 **添加事件源**，再到实例列表启用。密码单独保存在凭据存储中，不会出现在普通配置、实例列表、YAML 导出、历史版本或审计详情中。

启用后，实例的接收地址为：

```text
http(s)://<网关地址>/hooks/<实例ID>
```

未启用或被停用的实例不会接收上报；重新启用后恢复原地址。不同 Jenkins 应使用独立实例和不同凭据，便于分别启停、轮换和排查。

> Basic Auth 通过 HTTP 传输时没有加密，网络中的中间设备可以读取凭据。隔离内网允许使用 HTTP；网络条件允许时应优先使用 HTTPS。

## 2. 配置 Jenkins 插件

在 Jenkins 作业的 **Notification** 配置中新增 Endpoint：

| 配置项 | 建议值 |
| --- | --- |
| Format | `JSON` |
| Protocol | `HTTP` |
| URL Source | `Credentials Store`（推荐） |
| URL | `http://jenkins-user:jenkins-password@gateway.example.test/hooks/<实例ID>` |
| Timeout | 按内网延迟设置，默认 `30000` ms 即可 |
| Retries | 按需设置；网关按事件标识去重 |
| Event | 按需要的构建阶段选择 |
| Branch | 需要时填写 Jenkins `BRANCH_NAME` 的整串正则 |
| Log | 普通通知建议设为 `0` |
| Notes | 可填写要显示在通知中的备注 |

示例中的用户名、密码和域名均为虚构值，不要写入真实凭据。插件 1.18 从 URL 的 `user:password@` 部分生成 Basic Auth 请求头；插件直接使用 URL 中的用户信息，不会对 `%` 编码解码。为避免歧义，请为该实例生成只含英文字母、数字、`-`、`_` 的独立用户名和高强度密码。将**完整 URL** 保存为 Jenkins 的 **Secret text** 凭据并从 `Credentials Store` 选择；不要把含真实口令的 URL 保存为 `Plain Text`，因为插件会在构建日志中打印它。

### 阶段与事件类型

| 插件阶段 | 网关事件类型 | 说明 |
| --- | --- | --- |
| `QUEUED` | `jenkins.build.queued` | 构建排队 |
| `STARTED` | `jenkins.build.started` | 构建开始 |
| `COMPLETED` | `jenkins.build.completed` | 构建完成 |
| `FINALIZED` | `jenkins.build.finalized` | 构建最终完成 |

插件的 Event 过滤支持 `all`、`queued`、`started`、`completed`、`finalized`、`failed`、`failedAndFirstSuccess` 和 `manual`。网关只接受上述四个阶段；其他阶段（如手动步骤的 `NONE`）会被拒绝。同一构建的完成和最终完成是两个独立事件，即使构建结果相同也分别保留。

插件发送失败时会重试，并在重试中沿用同一阶段时间戳，因此网关会按事件标识去重。流水线步骤 `notifyEndpoints` 不执行端点的 Event 和 Branch 过滤。手动再次通知同一构建时，新的阶段时间戳会形成独立事件。注意 1.18 插件只将连接异常等抛出的错误视为失败，HTTP 4xx/5xx 不作为失败处理；接入后应在测试环境检查网关响应和事件记录。

### 分支过滤与日志

插件的 Branch 过滤只匹配环境变量 `BRANCH_NAME`，而报文中的 `build.scm.branch` 可能来自 `GIT_BRANCH`（例如 `origin/main`）。网关保留报文原值，不删除 `origin/` 等前缀，也不模拟插件端过滤。

`build.log` 和非敏感 `parameters` 不会进入公开规则字段或模板变量，但原始请求仍按现有接入流程保存和脱敏。普通构建通知建议将 Log 行数设为 `0`；`-1` 会发送完整日志，可能包含无法按字段脱敏的令牌或环境信息。

## 3. 在规则和模板中使用

事件的操作人保持为空，不用提交人填充。`data.scm.culprits` 保留提交人账号数组，可直接作为动态个人目标的来源字段；默认排除操作人不会误排除提交人。人员目录仍需将来源实例中的提交人账号关联到内网通或邮箱。插件 1.18 对 Pipeline 不填充提交人和变更文件列表；此时应选择固定目标，不要把空列表当成没有代码变更。

常用业务字段：

- `data.job.name`、`data.job.display_name`、`data.job.url`
- `data.build.number`、`data.build.phase`、`data.build.status`、`data.build.url`、`data.build.full_url`
- `data.build.timestamp`、`data.build.duration`、`data.build.notes`
- `data.scm.branch`、`data.scm.commit`、`data.scm.changes`、`data.scm.culprits`
- `data.test_summary.total`、`failed`、`passed`、`skipped`、`failed_tests`
- `data.artifacts` 保留文件名 → 位置 → URL 的映射；模板使用 `data.artifact_links` 遍历 `name`、`location` 和 `url`，不受产物文件名中的斜杠或点影响。

以下为建议的通知正文，可按团队需要另存为自定义模板：

```text
Jenkins 构建阶段：{{ data.build.phase }}
作业：{{ data.job.name }} · 构建 #{{ data.build.number }}
结果：{{ data.build.status | default("尚无结果") }}
链接：{% if data.build.full_url | default("") %}{{ data.build.full_url }}{% else %}{{ data.build.url | default("") }}{% endif %}
{% if data.build.notes | default("") %}备注：{{ data.build.notes }}
{% endif %}{% if data.scm.branch | default("") %}分支：{{ data.scm.branch }}
{% endif %}{% if data.scm.commit | default("") %}提交：{{ data.scm.commit }}
{% endif %}{% if data.scm.culprits | default("") %}提交人：{{ data.scm.culprits | join("、") }}
{% endif %}{% if data.test_summary | default("") %}测试：失败 {{ data.test_summary.failed | default("0") }} / 共 {{ data.test_summary.total | default("0") }}
{% endif %}{% if data.artifact_links | default("") %}{% for artifact in data.artifact_links %}产物：{{ artifact.name }}（{{ artifact.location }}） {{ artifact.url }}
{% endfor %}{% endif %}
```

在「消息模板 → 模板库」可以预览或复制四个内置 Jenkins 阶段模板。在「通知规则」选中 Jenkins 事件源后，从「从示例创建」选择阶段，即可生成绑定对应模板的未启用草稿。草稿默认不加过滤条件、不选投递渠道；请按需设置条件、渠道和目标，验证后再启用。只想收到一条构建结束通知时，选择「构建完成」或「构建最终完成」其中一个即可。

## 4. 核对接收

启用实例后，在测试环境使用配置在该实例上的测试用户名、密码和实例 ID 发送一条上报。插件 JSON 将作业字段和 `build` 放在顶层，没有 `job` 包装；`data.job` 是网关规范化后的字段：

```sh
curl --user jenkins-user --header 'Content-Type: application/json' \
  --data-binary @- 'http://gateway.example.test/hooks/<实例ID>' <<'JSON'
{"name":"demo-app","url":"job/demo-app/","build":{"number":12,"phase":"COMPLETED","status":"SUCCESS","timestamp":1730000000123}}
JSON
```

`curl` 会提示输入密码。首次成功返回 **HTTP `202`**；事件处理记录同时保留脱敏后的原始报文和规范化事件。用同一作业 URL、构建号、阶段和时间戳重投，返回 `"duplicate": true`，不会重复触发通知。

如果需要在安装前验证适配器，可直接对镜像内的适配器运行契约工具（`$IMAGE` 为已导入的网关镜像）：

```sh
docker run --pull never --network none --no-healthcheck --read-only \
  --entrypoint python "$IMAGE" \
  -B -m gateway.adapter_contract source /app/adapters/sources/jenkins-notification
```

契约工具不访问真实 Jenkins、生产配置或真实凭据。

协议基线：[notification-plugin 1.18 源码](https://github.com/jenkinsci/notification-plugin/tree/notification-1.18)。
